# cf-zt-cn-split

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

自动同步中国大陆 IP 段与直连域名到 Cloudflare Zero Trust 分流隧道（Split Tunnels），实现 CN 流量直连、其余流量走 WARP 的网络分流策略。

-----

## 功能简介

- 自动拉取最新中国大陆 IP 数据（来源：[soffchen/GeoIP2-CN](https://github.com/soffchen/GeoIP2-CN) 全运营商聚合版）
- 自动拉取精选 CN 直连域名（来源：[Loyalsoldier/surge-rules](https://github.com/Loyalsoldier/surge-rules) `direct.txt`）
- 每次同步默认设备策略；配置 `CF_PROFILE_ID` 时，同一轮也同步指定的自定义设备策略
- 对每个策略分别保留非脚本托管规则（exclude 模式下确保 16 条默认排除规则），并用最新 CN CIDR 替换上次托管项
- 只 PATCH 当前分流字段；某个策略合并后超过 4,000 条时跳过该策略写入，不截断或覆盖其现有规则
- 支持 `exclude`（CN 直连）和 `include`（仅 CN 走 WARP）两种模式
- 通过 GitHub Actions 定时自动运行，无需手动维护

-----

## 工作原理

```text
soffchen/GeoIP2-CN（完整有效唯一 CIDR）  Loyalsoldier/surge-rules（仅 TARGET_DOMAIN_N > 0 时读取）
                         ↓
                 cf-zt-cn-split.py
                         ↓ 分别 GET 默认策略和已配置的自定义策略
                         ↓ 对每个策略保留非托管项、替换脚本托管 CN 项
                         ↓ 单个策略若总数 > 4,000：跳过该策略写入
                         ↓ 分别 PATCH 该策略的当前字段（exclude / include）
                 Cloudflare 设备策略（默认 + 可选自定义）
```

### 分流优先级逻辑

```text
用户访问 baidu.com
  → 命中域名规则 *.baidu.com → DNS + 流量均走直连通道 ✅

用户访问未收录域名，但解析到国内 IP
  → 域名规则未命中 → IP 规则兜底命中 → 直连 ✅

用户访问未收录域名，IP 也未收录
  → 两层均未命中 → 走 WARP ⚠️（概率极低，可接受）
```

-----

## 前置要求

- Cloudflare Zero Trust 账户（免费版即可）
- 已在设备上部署 Cloudflare WARP 客户端
- Cloudflare API Token（限定目标账户，并具备 `Zero Trust Read` 与 `Zero Trust Write` 权限）

-----

## 快速开始

### 1. Fork 本仓库

点击右上角 **Fork** 按钮，将仓库复制到你的 GitHub 账户。

### 2. 配置 GitHub Secrets

进入仓库 **Settings → Secrets and variables → Actions**，添加以下 Secrets：

|Secret 名称|说明|是否必填|
|---|---|---|
|`CF_API_TOKEN`|限定目标 Cloudflare 账户，具备 `Zero Trust Read` 与 `Zero Trust Write` 权限|必填|
|`CF_ACCOUNT_ID`|Cloudflare 账户 ID|必填|
|`CF_PROFILE_ID`|要额外同步的自定义设备策略 ID；默认策略始终同步|工作流必填|

#### 如何获取 API Token

1. 前往 [Cloudflare Dashboard → API Tokens](https://dash.cloudflare.com/profile/api-tokens)
1. 点击 **Create Token**
1. 创建限定到目标 Cloudflare 账户的 Token，授予 `Zero Trust Read` 和 `Zero Trust Write`
1. 将 Token 直接保存为仓库 Actions Secret `CF_API_TOKEN`；不要把令牌放进代码或提交记录

### 3. 启用 GitHub Actions

进入仓库 **Actions** 标签页，启用 Workflow。默认每周日 UTC 03:00（北京时间 11:00）运行，也可手动触发。每轮同步默认设备策略和 `CF_PROFILE_ID` Secret 指定的自定义策略。若三个必需 Secret 任一缺失，工作流失败并跳过 Cloudflare 同步。

-----

## 配置说明

### 分流模式（MODE）

|模式           |行为                                   |
|-------------|-------------------------------------|
|`exclude`（默认）|CN IP 和域名加入排除列表，CN 流量**不走** WARP，直连出口|
|`include`    |CN IP 和域名加入包含列表，**只有** CN 流量走 WARP   |

大多数用户选择 `exclude` 模式：境外流量走 WARP，国内流量直连，兼顾速度与访问需求。

### 设备策略（PROFILE_ID）

- 默认设备策略始终参与同步
- 设置 `CF_PROFILE_ID` Secret：在同一轮中另外同步该 ID 对应的自定义设备策略
- 每个策略单独核算 4,000 条上限；超限时该策略不写入，其他策略仍会尝试同步

-----

## 规则配额分配

Cloudflare Zero Trust Split Tunnels 单策略最多支持 **4,000 条**规则。脚本先保留当前所有非托管项；`exclude` 模式另确保以下 16 条默认本地/特殊用途排除项存在，再加入去重后的最新 CN 规则：

|规则类型|数量|数据来源|
|---|---:|---|
|非托管现有规则|保留当前策略中的全部条目；exclude 模式确保 16 条默认项|Cloudflare 当前设备策略|
|域名规则（`host`）|`TARGET_DOMAIN_N` 条（当前 0）|Loyalsoldier `direct.txt`|
|CN IP 规则（`address`）|源文件全部有效且唯一的 CIDR（当前约 3,860 条）|soffchen `CN-ip-cidr.txt`|
|单个策略总计|必须 ≤ 4,000 条；超出时跳过该策略写入|—|

> 新托管规则使用 `cf-zt-cn-split: CN IP` / `cf-zt-cn-split: CN Domain` 描述；旧版的 `CN IP` / `CN Domain` 标记会在下次运行时迁移替换。已有非托管条目（包括用户自己的路由）不会被清除。
> 当前 `TARGET_DOMAIN_N = 0`，域名规则关闭，因此脚本只读取 IP 源；若后续启用域名规则，域名先于 IP 加入。脚本不会为通过配额而截断源数据。

-----

## 数据源说明

### IP 数据源

|数据源                                                                                    |实测条目数       |状态  |备注              |
|---------------------------------------------------------------------------------------|------------|----|----------------|
|[soffchen/GeoIP2-CN](https://github.com/soffchen/GeoIP2-CN) `CN-ip-cidr.txt`          |约 3860 条（随源更新）|当前使用|全运营商聚合；与保留规则合并后必须不超过 4000 条|
|[gaoyifan/china-operator-ip](https://github.com/gaoyifan/china-operator-ip) `china.txt`|~4397 条     |备用  |如手动换用且合计超限，脚本停止同步，不自动截断|
|[IPdeny aggregated](https://www.ipdeny.com/ipblocks/data/aggregated/cn-aggregated.zone)|~2200 条     |备用  |条目更少，可完整载入            |
|[metowolf/iplist](https://github.com/metowolf/iplist) `china.txt`                      |~1700 条     |备用  |条目最少                      |

### 域名数据源

|数据源                                                                                 |条目数                 |状态  |备注                         |
|------------------------------------------------------------------------------------|--------------------|----|---------------------------|
|[Loyalsoldier/surge-rules](https://github.com/Loyalsoldier/surge-rules) `direct.txt`|约 11 万条|已接入，当前不读取、不下发|仅当 `TARGET_DOMAIN_N > 0` 时获取并过滤；当前 `TARGET_DOMAIN_N = 0`|

-----

## 本地运行

```bash
# 安装依赖
pip install -r requirements.txt

# 设置环境变量
export CF_API_TOKEN="your_api_token"
export CF_ACCOUNT_ID="your_account_id"
export CF_PROFILE_ID="your-custom-profile-id"   # 可选；默认策略始终同步，填写后同时同步该自定义策略
export MODE="exclude"

# 运行脚本
python cf-zt-cn-split.py
```

正常输出示例（数据源数量会随更新变化）：

```
🔄 拉取最新 CN geo 数据...
   IP 数据源获取到 3860 条唯一有效 CIDR
   域名规则已关闭（TARGET_DOMAIN_N=0）
   保留非托管规则：16 条 | 补回默认规则：0 条 | 替换托管旧规则：3860 条 | 新托管规则：3860 条
   合计：3876 条 | Mode: exclude
✅ 同步并验证成功！3876 条路由 | Mode: exclude
```

-----

## GitHub Actions 定时任务

默认配置为**每周日** UTC 03:00（北京时间 11:00）自动运行（cron：`0 3 * * 0`），也可在 Actions 页面点击 **Run workflow** 手动触发。每轮同步默认设备策略与 Actions Secret `CF_PROFILE_ID` 指定的自定义设备策略；若缺少该 Secret，则工作流失败并跳过同步。

如需修改定时频率，编辑 `.github/workflows/` 下 workflow 文件中的 `cron` 表达式。

-----

## 常见问题

**Q：同步成功后 WARP 客户端需要重启吗？**  
A：不需要，Cloudflare Zero Trust 策略更新后会自动下发到已连接的 WARP 客户端。

**Q：报错 `invalid number of rules, number of rules cannot be greater than 4000`？**  
A：某个策略中的非托管规则加上默认项和最新 CN 规则超过 4,000 条时，脚本会在该策略 PATCH 前跳过写入，不截断数据源；同一轮的其他策略仍会尝试同步。请检查超限策略的规则总数或调整数据源后再运行。

**Q：报错 `invalid exclude value` 或 `invalid domain name`？**  
A：API payload 格式错误或域名包含非法字符，请确保使用最新版本脚本（已内置正则过滤）。

**Q：报错 `404 Not Found`？**  
A：数据源 URL 失效，请检查脚本中 `IP_URL` / `DOMAIN_URL` 是否仍然可访问，并切换至备用数据源。

**Q：如何确认规则已生效？**  
A：前往 Cloudflare Zero Trust Dashboard → **Settings → WARP Client → Device settings → 对应策略 → Split Tunnels**，查看规则列表是否已更新。

**Q：为什么当前没有域名规则？**  
A：域名配额常量 `TARGET_DOMAIN_N` 当前为 0，即只下发 IP CIDR 规则。改为大于 0（例如 100）后，域名规则会排在 IP 前面；脚本会保留所有源规则并在总数超过 4,000 时停止，不会自动截断 IP 规则，因此应先核算总量。

-----

## 许可证

本项目基于 [MIT License](LICENSE) 开源，许可证全文见仓库根目录的 [`LICENSE`](LICENSE) 文件。
