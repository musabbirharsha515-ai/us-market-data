# 美股建仓观察 · 公共数据仓库

这是「指数监控」PWA 的**独立公共数据仓库**，负责生成并静态分发两个公共 JSON：`public/us_data.json`（CAPE / 利率 / 价格）与 `public/us_div.json`（股息率历史 / 增量 / 修订 / 利率）。
面板前端静默读取该文件展示「美股建仓观察」模块。

> **隐私边界（硬性）**：本仓库**禁止**存放任何个人投资数据 —— 持仓、资金账本、
> 现金、成交记录、网格策略与档位、长期目标、折溢价提醒设置、点位档案、
> `sharecode`、备份文件、以及任何 `wb_fund_v1` / `wb_grid_v1` / `wb_shares_v1` 内容。
> CI 内置 `scripts/privacy_guard.py` 会在每次构建时扫描并拒绝违规内容。
> 本仓库只含公开市场历史数据与派生指标。

## 数据口径（用户 2026-12-01 确认）

| 项 | 口径 |
| --- | --- |
| 官方月度 CAPE | Shiller 官方 `ie_data.xls` 最新月度值，单独字段 `cape.official_value` / `official_month`，**仅在详情标签展示** |
| 日度估算 CAPE | 最新真实收盘 ÷ 官方月均价格与 CAPE 反推的 10 年平均实际盈利，字段 `cape.daily_estimate`，**首页展示** |
| 当前值统一口径 | `cape.current = cape.daily_estimate`；分位 / σ 位置 / 回归压力 / 席勒盈利收益率 / 超额席勒收益率 / 估值回撤**全部以它为当前值** |
| 标准差 | 样本标准差 (n−1)，样本 1990-01 起 |
| 分位 | 「严格小于当前值的样本占比」，样本 1990-01 起 |
| 参考图 | 仅用于首次交叉验证，**不写入产物、不参与任何正式运行计算**；CI 断言禁止 `37.95` / `−0.145` 等参考值出现 |
| 全历史均值 | 独立计算，统计起点 1881-01 明确注明，不强行匹配参考图 17.27 |
| 建仓预算系数 | 可调整的**候选策略**，未验证、未批准为正式投资规则；不输出确定性买入金额 |
| 实际利率 | 美国财政部 `Daily Treasury Par Real Yield Curve` 的 `10 YR`（**非** FRED `DFII10`），已标注序列口径 |

### 数据源与有效日期（各自独立记录）

| 源 | 用途 | asof 类型 | 本次有效日期 | 更新频率 |
| --- | --- | --- | --- | --- |
| `shillerdata.com` → `ie_data.xls` | 官方月度 CAPE / 盈利 / CPI / 月均价 | 月 | 2026-11 | 月度 |
| `home.treasury.gov` 名义收益率 CSV | 10Y / 30Y 名义 | 日 | 11/30/2026 | 每交易日 |
| `home.treasury.gov` 实际收益率 CSV | 10Y 实际 | 日 | 11/30/2026 | 每交易日 |
| 新浪 `.INX` 日线 JSONP | 标普500 价格 | 日 | 2026-11-30 | 每交易日 |
| GitHub raw CAPE CSV | 仅交叉校验 | 月 | 2026-10-01 | 学术快照 |

每个源在 `sources.<key>` 中单独记录 `asof` / `asof_kind` / `stale` / `age_days`；
`stale=true` 的源在页面标「上次有效」，**旧数据绝不标为「最新」**。
派生指标在 `rates.basis` 与 `rates.asof` 中逐项记录依赖源与有效日期。

## XLS 解析与数据完整性

环境无 pandas / xlrd，生成器使用纯 Python 版 OLE2 + BIFF8 解析器（`parse_xls.py`），
并在 `validate_ole()` / `validate_series()` 中做准入校验：

- OLE2 魔数、扇区大小、FAT 链闭合、Workbook 流大小、Data sheet 单元格数
- 月份严格递增且**连续无缺月**、无重复、日期不早于 2020-01、不晚于今天
- CAPE 全部有限且 0 < CAPE < 200、尾部 12 个月非空
- 相邻月跳变 >50% 记录告警（1932-08 为历史真实剧变），比例超 5% 直接拒绝
- 最近 60 个月至少 12 个有效价格（日度估算所需）、earnings / CPI 覆盖率 ≥50%
- 任一 `errors` 非空 → 生成器抛错 → 保留上一版有效产物，**绝不写 0 值 / 虚构值**

## 启用 GitHub Actions 云端自动更新

本机无 GitHub 凭据，仓库内容已准备好，推送后即可启用：

```bash
# 1. 在 GitHub 新建一个空仓库（例如 us-market-data），不要勾选初始化文件
cd us_data_repo
git remote add origin https://github.com/<你的用户名>/us-market-data.git
git branch -M main
git push -u origin main

# 2. 仓库 Settings → Pages → Build and deployment → Source 选 "GitHub Actions"
# 3. 仓库 Actions → "us-market-data-update" → Run workflow（workflow_dispatch 手动触发一次）
#    之后按 cron '17 6 * * 1-5'（工作日 UTC 06:17）自动运行
# 4. 数据地址：https://<你的用户名>.github.io/us-market-data/us_data.json
```

工作流每次：真实抓取 5 源 → 完整性校验 → `validate_artifact.py` 口径/隐私断言 →
`privacy_guard.py` 仓库扫描 → 提交刷新后的 `public/us_data.json` → 部署 GitHub Pages。
**构建或校验失败时恢复上一版产物，不部署半成品**；手机关闭 PWA 后数据仍在云端更新。

### 面板端切换到云端数据源

模块设置里把「数据地址」填为上面的 Pages URL 即可（无需改代码）。
留空时默认读取面板同源的 `./us_data.json`，并**自动继承当前地址的 `sharecode` 参数**（该站点要求所有静态资源带 sharecode，否则返回 403）；离线则回退内置真实快照并标「上次有效」。
前端缓存键 `wb_us_v1` 已加入 `BK_SKIP`，**公共数据不进 sharecode 备份**；
个人预算与系数存在 `wb_us_cfg_v1`，会随备份恢复。

## 本地等价验证

```bash
bash scripts/ci_local.sh                 # 复刻 workflow 构建 + 断言 + 隐私扫描
python us_build.py --samples --out /tmp/t.json    # 用已保存的真实响应样本离线重放
python us_build.py --force-fail shiller --out /tmp/t.json  # 演练主源失败保留上次有效数据
```

`scripts/validate_artifact.py` 把用户的 6 项重点检查固化为 CI 硬断言，包括：
超额席勒收益率必须 ≈ −0.158pp（而非 −0.145）、派生指标同源同口径、
参考值不得出现、XLS 校验通过、各源独立 asof、产物不含个人数据。
