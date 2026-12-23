import ipaddress
import os
import re
import requests

CF_API_TOKEN = os.getenv("CF_API_TOKEN", "")
ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID", "")
PROFILE_ID = os.getenv("CF_PROFILE_ID", "").strip()
MODE = os.getenv("MODE", "exclude").strip().lower()  # exclude=CN直连 | include=只有CN走WARP
ALLOWED_MODES = {"exclude", "include"}

MAX_RULES = 4000
TARGET_DOMAIN_N = 0  # 期望域名条数；当前为 0，即只下发 IP 规则

API_BASE = "https://api.cloudflare.com/client/v4"

# 脚本托管规则使用唯一描述；同时识别旧版脚本写入的描述以便迁移。
MANAGED_DESCRIPTIONS = {
    "CN IP",
    "CN Domain",
    "cf-zt-cn-split: CN IP",
    "cf-zt-cn-split: CN Domain",
}

# exclude 模式始终确保 Cloudflare 默认本地/特殊用途规则存在。
# 若这些规则已存在，则保留 API 返回的原对象及其描述；仅补回缺失项。
DEFAULT_EXCLUDE_ENTRIES = [
    {"address": "ff05::/16"},
    {"address": "ff04::/16"},
    {"address": "ff03::/16"},
    {"address": "ff02::/16"},
    {"address": "ff01::/16"},
    {"address": "fe80::/10", "description": "IPv6 Link Local"},
    {"address": "fd00::/8"},
    {"address": "255.255.255.255/32", "description": "DHCP Broadcast"},
    {"address": "240.0.0.0/4"},
    {"address": "224.0.0.0/24"},
    {"address": "192.168.0.0/16"},
    {"address": "192.0.0.0/24"},
    {"address": "172.16.0.0/12"},
    {"address": "169.254.0.0/16", "description": "DHCP Unspecified"},
    {"address": "100.64.0.0/10"},
    {"address": "10.0.0.0/8"},
]

# 合法域名正则：只保留标准域名格式，过滤脏数据。
VALID_DOMAIN_RE = re.compile(r"^([a-zA-Z0-9]([a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,}$")

# 数据源
DOMAIN_URL = "https://raw.githubusercontent.com/Loyalsoldier/surge-rules/release/direct.txt"
IP_URL = "https://raw.githubusercontent.com/soffchen/GeoIP2-CN/release/CN-ip-cidr.txt"


def validate_config():
    if not CF_API_TOKEN or not ACCOUNT_ID:
        raise ValueError("缺少 CF_API_TOKEN 或 CF_ACCOUNT_ID 环境变量；请检查 Actions Secrets")
    if MODE not in ALLOWED_MODES:
        raise ValueError(f"非法 MODE: {MODE}，只允许 {'/'.join(sorted(ALLOWED_MODES))}")


def api_headers():
    return {
        "Authorization": f"Bearer {CF_API_TOKEN}",
        "Content-Type": "application/json",
    }


def get_cn_cidrs():
    """拉取并校验唯一 CN CIDR；空数据或全为非法项时拒绝同步。"""
    response = requests.get(IP_URL, timeout=30)
    response.raise_for_status()

    cidrs = []
    seen = set()
    invalid = 0
    for raw_line in response.text.splitlines():
        line = raw_line.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        try:
            cidr = str(ipaddress.ip_network(line, strict=False))
        except ValueError:
            invalid += 1
            continue
        if cidr not in seen:
            seen.add(cidr)
            cidrs.append(cidr)

    if invalid:
        print(f"   忽略 {invalid} 条非法 IP/CIDR 行")
    if not cidrs:
        raise RuntimeError("CN IP 数据源没有有效 CIDR；为避免清空现有托管规则，已停止同步")
    print(f"   IP 数据源获取到 {len(cidrs)} 条唯一有效 CIDR")
    return cidrs


def get_cn_domains():
    """拉取并过滤精选 CN 直连域名；仅 TARGET_DOMAIN_N 大于 0 时调用。"""
    response = requests.get(DOMAIN_URL, timeout=30)
    response.raise_for_status()
    domains = []
    seen = set()
    for raw_line in response.text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("DOMAIN-SUFFIX,"):
            line = line.replace("DOMAIN-SUFFIX,", "", 1).strip()
        line = line.lstrip(".")
        if line and VALID_DOMAIN_RE.match(line):
            host = f"*.{line}"
            if host not in seen:
                seen.add(host)
                domains.append(host)
    print(f"   域名数据源获取到 {len(domains)} 条唯一合法域名")
    return domains


def route_key(entry):
    """生成规范化路由键，并拒绝结构不合法的现有条目。"""
    if not isinstance(entry, dict):
        raise ValueError(f"设备策略中存在非对象路由项：{entry!r}")
    address = entry.get("address")
    host = entry.get("host")
    if bool(address) == bool(host):
        raise ValueError(f"路由项必须且只能包含 address 或 host：{entry!r}")
    if address:
        try:
            address = str(ipaddress.ip_network(address, strict=False))
        except ValueError:
            address = str(address).strip()
        return ("address", address)
    return ("host", str(host).strip().lower())


def is_managed_route(entry):
    """兼容识别旧脚本和当前脚本标记的 CN 路由。"""
    return (
        entry.get("description") in MANAGED_DESCRIPTIONS
        and bool(entry.get("address") or entry.get("host"))
    )


def api_url_for_profile(profile_id):
    """返回指定策略的 API URL；空 ID 表示默认策略。"""
    base = f"{API_BASE}/accounts/{ACCOUNT_ID}/devices/policy"
    return f"{base}/{profile_id}" if profile_id else base


def get_current_routes(profile_id=None):
    """读取当前模式路由；读取失败时立即停止，绝不以空列表覆盖。"""
    if profile_id is None:
        profile_id = PROFILE_ID
    response = requests.get(
        api_url_for_profile(profile_id), headers=api_headers(), timeout=(10, 60)
    )
    response.raise_for_status()
    try:
        body = response.json()
    except ValueError as exc:
        raise RuntimeError("Cloudflare 读取策略返回了无效 JSON；已停止同步") from exc
    if body.get("success") is not True:
        raise RuntimeError(f"Cloudflare 读取策略失败：{body.get('errors')}")
    result = body.get("result")
    current = result.get(MODE) if isinstance(result, dict) else None
    if not isinstance(current, list):
        raise RuntimeError(f"Cloudflare 策略中没有有效的 {MODE} 路由列表；已停止同步")
    # 检查每个已有对象的结构；未知/异常数据不能被脚本无声丢弃。
    for entry in current:
        route_key(entry)
    return current


def prepare_routes(current_routes, cidrs, domains):
    """保留非托管项，替换旧托管 CN 项，并在超限前失败关闭。"""
    preserved = []
    removed_managed = 0
    seen_keys = set()
    for entry in current_routes:
        if is_managed_route(entry):
            removed_managed += 1
            continue
        preserved.append(entry)
        seen_keys.add(route_key(entry))

    # 确保 exclude 的 16 条默认本地/特殊用途规则始终保留。
    defaults_added = 0
    if MODE == "exclude":
        for entry in DEFAULT_EXCLUDE_ENTRIES:
            key = route_key(entry)
            if key not in seen_keys:
                preserved.append(entry.copy())
                seen_keys.add(key)
                defaults_added += 1

    max_domains = min(TARGET_DOMAIN_N, len(domains))
    domain_entries = [
        {"host": host, "description": "cf-zt-cn-split: CN Domain"}
        for host in domains[:max_domains]
    ]
    ip_entries = [
        {"address": cidr, "description": "cf-zt-cn-split: CN IP"}
        for cidr in cidrs
    ]
    generated = domain_entries + ip_entries

    new_entries = []
    for entry in generated:
        key = route_key(entry)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        new_entries.append(entry)

    routes = preserved + new_entries
    if not generated:
        raise RuntimeError("没有生成任何 CN 路由；为避免清空现有托管规则，已停止同步")
    if len(routes) > MAX_RULES:
        raise RuntimeError(
            f"合并后共 {len(routes)} 条，超过 Cloudflare {MAX_RULES} 条上限；"
            "为保留所有非托管规则，本次未发送更新。请减少/更换源规则后再试。"
        )
    return routes, removed_managed, len(preserved) - defaults_added, defaults_added, len(new_entries)


def update_split_tunnels(cidrs, domains, profile_id=None):
    if profile_id is None:
        profile_id = PROFILE_ID
    profile_name = "默认配置档" if not profile_id else f"自定义配置档 {profile_id}"
    current = get_current_routes(profile_id)
    routes, old_managed, retained, defaults_added, new_managed = prepare_routes(
        current, cidrs, domains
    )
    print(
        f"   [{profile_name}] 保留非托管规则：{retained} 条 | 补回默认规则：{defaults_added} 条 | "
        f"替换托管旧规则：{old_managed} 条 | 新托管规则：{new_managed} 条"
    )
    print(f"   [{profile_name}] 合计：{len(routes)} 条 | Mode: {MODE}")

    # 只 PATCH 当前模式字段；不再 PUT 整份规则数组，也不截断用户规则。
    response = requests.patch(
        api_url_for_profile(profile_id),
        json={MODE: routes},
        headers=api_headers(),
        timeout=(10, 60),
    )

    ok = response.status_code in (200, 204)
    body = {}
    if response.status_code == 200:
        try:
            body = response.json()
        except ValueError:
            ok = False
        if body.get("success") is False:
            ok = False
    if not ok:
        print(f"❌ 失败 {response.status_code}: Cloudflare API 请求未成功")
        if body.get("errors"):
            print(f"   错误详情：{body['errors']}")
        response.raise_for_status()
        raise RuntimeError("Cloudflare API 更新未成功")

    # 写入后读回核验数量和地址集合；若 API 返回不一致则让工作流标记失败。
    actual = get_current_routes(profile_id)
    expected_keys = {route_key(entry) for entry in routes}
    actual_keys = {route_key(entry) for entry in actual}
    if len(actual) != len(routes) or actual_keys != expected_keys:
        raise RuntimeError(
            f"Cloudflare 更新后读回校验不匹配：提交 {len(routes)} 条，读回 {len(actual)} 条"
        )
    print(f"✅ [{profile_name}] 同步并验证成功！{len(actual)} 条路由 | Mode: {MODE}")


def configured_profile_ids():
    """默认策略始终同步；配置 CF_PROFILE_ID 时再同步该自定义策略。"""
    profiles = [""]
    custom_profile_id = PROFILE_ID.strip()
    if custom_profile_id and custom_profile_id not in profiles:
        profiles.append(custom_profile_id)
    return profiles


def sync_profiles(cidrs, domains, profile_ids=None):
    """逐档同步；任一档失败时仍尝试其余档，最后以失败状态结束。"""
    if profile_ids is None:
        profile_ids = configured_profile_ids()
    errors = []
    for profile_id in profile_ids:
        profile_name = "默认配置档" if not profile_id else f"自定义配置档 {profile_id}"
        try:
            update_split_tunnels(cidrs, domains, profile_id=profile_id)
        except Exception as exc:
            print(f"❌ [{profile_name}] 同步失败：{exc}")
            errors.append((profile_name, exc))
    if errors:
        names = "、".join(name for name, _ in errors)
        raise RuntimeError(f"以下配置档同步失败：{names}") from errors[0][1]


def main():
    validate_config()
    print("🔄 拉取最新 CN geo 数据...")
    cidrs = get_cn_cidrs()
    domains = get_cn_domains() if TARGET_DOMAIN_N > 0 else []
    if TARGET_DOMAIN_N == 0:
        print("   域名规则已关闭（TARGET_DOMAIN_N=0）")
    sync_profiles(cidrs, domains)


if __name__ == "__main__":
    main()
