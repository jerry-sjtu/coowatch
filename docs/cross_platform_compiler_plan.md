# Coowatch 跨平台表盘编译与适配技术方案（多期路线图）

> [!IMPORTANT]
> 本方案立足 Coowatch 现有架构（Django + Vue 3 + CFF v1 + 异步 Worker 队列 + 发行与分账体系），将产品能力从**“手工上传终包的协作工作室”**平滑演进为**“一次设计（CFF v2）→ 多端自动适配与云端编译 → 跨生态分发与分账”**的跨平台表盘工作台。全方案兼容并保留现有 Phase 1–4 的华为与 Apple 历史数据与流程。

---

## 一、总体架构设计

### 1.1 核心定位与边界划分

不同手表生态的底层分发与编译规则差异极大，架构上采用 **“统一设计源 + 平台适配层 + 隔离云端编译 + 差异化分发通道”** 的分层策略：

- **设计层（统一）**：以升级后的 **CFF v2（Coowatch Face Format）** 作为单一权威中间表示（IR），支持“主设计 + 平台局部覆写（Platform Overrides）”。
- **编译层（插件化 Emitter）**：每个目标平台由独立的编译器模块负责把 CFF v2 转换为原生工程并调用官方工具链无头构建：
  - **Wear OS**：声明式 WFF XML → 无代码 APK/AAB + 官方 `validator-push-cli` 校验与 `validationToken`。
  - **Garmin**：生成 Monkey C 源码 + 位图字体（BMFont）+ 分辨率桶资源 → 无头 `monkeybrains.jar` 编译为 `.iq`（上架商店）与 `.prg`（真机侧载）。
  - **华为 / Apple**：继续兼容现有人工终包登记流程，后续可按需接入 `HuaweiHwtEmitter`。
- **分发与发行归属（双轨策略）**：
  - **Wear OS & Garmin（平台统一发行与分账为主）**：正式发布包统一由 **Coowatch 平台主体签名、上架官方商店（Google Play / Garmin Connect IQ Store）并按共创份额自动结算分账**；Phase 8 起 Wear OS 叠加自有 Watch Face Push 独立市场 App。
  - **不支持外部/第三方独立市场的 OS（如华为、Apple 等封闭生态）**：平台不代登录渠道，支持按现有许可与主理人权限门禁**导出素材包 / 制作工程 / 未签名构建包**，供合资格的独立作者用自有官方开发者账号上架，并沿用既有渠道核验与报表分账流程。

### 1.2 系统组件与数据流

```mermaid
flowchart TB
    subgraph Web["前端工作室 (Vue 3 + Canvas 2D)"]
        Editor["Editor.vue<br/>CFF v2 设计 / AOD 切换 / 多端预览"]
        Override["平台覆写与差异同步<br/>(基于三方合并)"]
    end

    subgraph Backend["Django Web 服务 (轻量镜像)"]
        API["Studio / Releases / Catalog / Finance API"]
        Planner["Adaptation Planner<br/>(Schema校验 / 能力降级 / 许可复核)"]
        DB[("MySQL 8.4<br/>Variant / Revision / Build / Task")]
        R2[("私有对象存储 R2<br/>素材原图 / 编译产物 / 校验报告")]
    end

    subgraph StandardWorker["现有 Worker (轻量镜像)"]
        Q1["uploads / generation / checks 队列"]
    end

    subgraph CompilerWorker["独立编译 Worker (Dockerfile.compiler)"]
        Q2["compile 队列消费器"]
        WFF["WearOsWffEmitter<br/>aapt2 + apksigner + validator-push-cli"]
        CIQ["GarminCiqEmitter<br/>BMFont + 量化 + monkeybrains.jar"]
        Sandbox["子进程沙箱<br/>(超时 / 内存 / 临时目录隔离)"]
    end

    subgraph Channels["外部渠道与客户端"]
        Play["Google Play / 自研 Wear OS 6 Push App"]
        IQStore["Garmin Connect IQ Store"]
        Existing["华为主题市场 / Apple Safari"]
    end

    Editor --> API
    Override --> API
    API --> Planner --> DB
    API --> R2
    DB --> Q1
    DB --> Q2
    Q2 --> Sandbox
    Sandbox --> WFF
    Sandbox --> CIQ
    WFF --> R2
    CIQ --> R2
    WFF --> DB
    CIQ --> DB
    R2 --> Play
    R2 --> IQStore
    R2 --> Existing
```

---

## 二、核心基石：CFF v2 中间表示与多端适配模型

现有 [cff.schema.json](../backend/apps/studio/cff.schema.json) 仅支持 `time`、`date`、`image` 三种图层，无法满足 Garmin（重数据仪表盘）和 Wear OS（重 Complication 与 AOD）的商业化需求。

### 2.1 CFF v2 结构演进（兼容 v1，Phase 5 锁定 6 类核心组件 + AOD）

保留 `schemaVersion: 1` 的读取与校验兼容，新增 `schemaVersion: 2`。**Phase 5 严格锁定 6 类核心图层（`image`、`time`、`date`、`hand`、`metric`、`arc`）与 `aod` 配置**；复杂帧动画、粒子效果、自定义脚本表达式与 `complication` 开放槽统一后置到 Phase 7+ 扩展，确保首期跨端编译器稳定可控。

```json
{
  "schemaVersion": 2,
  "profileVersion": 1,
  "target": "wearos-round-450",
  "theme": "tide",
  "aod": {
    "enabled": true,
    "maxOnPixelRatio": 0.10,
    "dimColor": "#8A8A8A",
    "pixelShift": true
  },
  "layers": [
    {
      "id": "bg",
      "type": "image",
      "asset": "uuid...",
      "anchor": [0.5, 0.5],
      "fit": "cover",
      "crop": [0, 0, 1, 1],
      "aodVisible": false
    },
    {
      "id": "clock",
      "type": "time",
      "anchor": [0.5, 0.32],
      "size": 0.18,
      "color": "#FFFFFF",
      "font": "round",
      "format": "HH:mm",
      "aodVisible": true,
      "aodStyle": "outline"
    },
    {
      "id": "hr",
      "type": "metric",
      "binding": "heart_rate",
      "anchor": [0.28, 0.68],
      "size": 0.06,
      "color": "#FF6B6B",
      "template": "{value} BPM",
      "fallback": "steps",
      "aodVisible": false
    },
    {
      "id": "battery_ring",
      "type": "arc",
      "binding": "battery_pct",
      "anchor": [0.5, 0.5],
      "radius": 0.46,
      "stroke": 0.025,
      "startAngle": -135,
      "sweepAngle": 270,
      "color": "#4ADE80",
      "trackColor": "#1F2937",
      "aodVisible": false
    },
    {
      "id": "minute_hand",
      "type": "hand",
      "unit": "minute",
      "anchor": [0.5, 0.5],
      "length": 0.36,
      "width": 0.018,
      "color": "#FFFFFF",
      "aodVisible": true
    }
  ]
}
```

### 2.2 新增图层与语义能力映射表

通过 **语义化数据槽（Semantic Data Binding）** 屏蔽各平台 API 差异，不支持的指标按 `fallback` 自动降级并在编译报告中给出 Warning：

| CFF v2 组件 / 指标 | Wear OS (WFF XML) | Garmin (Connect IQ / Monkey C) | 华为 / Apple 兼容策略 |
| :--- | :--- | :--- | :--- |
| `time` / `date` | `<DigitalClock>` / `<TimeText>` | `System.getClockTime()` + `Gregorian.info()` | 原生保留 |
| `hand` (时/分/秒针) | `<AnalogClock>` + `<HourHand>`/`<MinuteHand>` | 矢量多边形旋转或预渲染旋转位图 | 华为支持；Apple 忽略/提示 |
| `metric: battery_pct` | `[BATTERY_PERCENT]` | `System.getSystemStats().battery` | 华为控件 / Apple 不支持 |
| `metric: steps` | `[STEP_COUNT]` | `ActivityMonitor.getInfo().steps` | 同上 |
| `metric: heart_rate` | `[HEART_RATE]` | `Activity.getActivityInfo().currentHeartRate` + `SensorHistory` 兜底 | 同上 |
| `metric: calories` | `[STEP_PERCENT]` / Health 表达式 | `ActivityMonitor.getInfo().calories` | 同上 |
| `metric: weather_temp` | `[WEATHER.TEMPERATURE]` (WFF v2+) | `Toybox.Weather.getCurrentConditions()` | 按平台降级 |
| `metric: body_battery` | 降级为 `fallback`（Phase 7+ 映射到 Complication） | `SensorHistory.getBodyBatteryHistory()` | 降级为 `fallback` |
| `arc` (进度弧) | `<PartDraw><Arc>` + `SweepAngle` 表达式 | `dc.drawArc()`（AMOLED 启用抗锯齿） | 华为支持 / Apple 静态提示 |
| `complication` / 动画 / 自定义表达式 *(Phase 7+)* | `<ComplicationSlot>` / WFF 动画与表达式 | App `Properties` 枚举配置 / 有限帧动画 | 静态降级或忽略 |

### 2.3 “主干共享 + 平台局部覆写”协作机制

复用现有 [models.py](../backend/apps/studio/models.py#L22-L59) 中的 `Variant` 与 `Revision.source` 字段，以及 [design.py](../backend/apps/studio/design.py#L101-L120) 中的图层级三方合并逻辑：

1. **主变体（Primary Variant）与派生同步**：作者在一个主力圆屏变体（如 `wearos`）完成 80% 布局后，点击“派生/同步到 Garmin 或华为”，系统自动执行 **坐标归一化映射 + 能力降级检测 + 许可校验**（仍严格遵循 [design.py](../backend/apps/studio/design.py#L179) 的禁改编素材跨端限制）。
2. **差异合并保留微调**：后续主设计改动背景或指针颜色时，通过图层 ID 级三方合并（`base` = 上次同步点，`head` = 当前目标端，`proposed` = 新主设计）推送变更，**保留设计师在 Garmin 端单独调过的字号、边距或隐藏图层**，避免每次修改主稿都要重调四端。

---

## 三、云端编译引擎与基础设施设计

### 3.1 队列、容器解耦与 Railway 部署可行性

现有 [Dockerfile](../Dockerfile) 是极简 `python:3.12-slim`（仅运行 Web 和轻量 Worker）。引入 JDK、Android Build-Tools 和 Garmin SDK 会让镜像膨胀到 1.5GB+，因此拆分为两套镜像，共享同一代码库、MySQL 和 R2 存储：

- **Web & 轻量 Worker 服务（沿用现 `Dockerfile`）**：继续消费 `--queue uploads`、`--queue generation`、`--queue checks`。
- **独立 `compiler` 服务（新增 `Dockerfile.compiler`）**：
  - 基础环境：`eclipse-temurin:17-jdk` + Python 3.12 + `libfreetype`（BMFont 渲染）。
  - Wear OS 工具链：Android SDK `build-tools`（仅保留 `aapt2`、`zipalign`、`apksigner`）+ Google Maven `validator-push-cli-<version>.jar`。
  - Garmin 工具链：Garmin Connect IQ SDK（`monkeybrains.jar` + 精选目标机型设备描述目录 `Devices/`）。
  - 启动命令：`python manage.py worker --queue compile`（在 [worker.py](../backend/apps/assets/management/commands/worker.py#L12-L16) 中注册 `compile` 队列，默认 `all` 仅在检测到编译器环境变量开启时加入，避免本地开发强依赖 JDK）。

> [!TIP]
> **Railway 多服务部署完全可行且非常契合现有架构**：
> 1. **同仓库多服务**：Railway 原生支持在同一项目下基于同一个 Git 仓库创建第 3 个服务 `compiler`，通过 Service 设置或 `railway.json` 指定 `dockerfilePath: "Dockerfile.compiler"`，直接复接现有私有网络里的 MySQL 与 Cloudflare R2 环境变量。
> 2. **私有 Garmin SDK 合规分发（无需自建私有 Docker Registry）**：由于 Connect IQ SDK 不可放入公开仓库或公开镜像，推荐把打包好的 SDK + 精选 `Devices/` 压缩包存放在你们**已有的私有 R2 桶**的受控前缀（例如 `toolchain/ciq-sdk-<ver>.tar.zst`）；`compiler` 服务挂载一块小型 Railway Persistent Volume（如 2GB），容器启动脚本先校验本地卷缓存 SHA-256，缺失或版本升级时再从私有 R2 拉取解压，既不膨胀 Git 仓库、又完全合规且冷启动极快。
> 3. **按需扩缩与资源隔离**：`compiler` 服务单独配置内存上限（建议 2GB–4GB RAM）与低并发数（如每副本 1–2 个编译线程），与 Web 服务完全物理隔离，编译高峰不会拖慢编辑器与公开预览页。

### 3.2 新增数据模型（`apps.compiler`）

新增独立 Django App `backend/apps/compiler/`，与现有 `studio`、`assets`、`releases` 解耦：

- **`Build` 模型**：
  - `public_id`（UUID）、`project`、`variant`、`revision`（强绑定具体 CFF 修订版，确保可溯源）
  - `task`（`OneToOneField` 指向 `studio.Task`，复用现有租约 `lease`、重试与状态机）
  - `target_format`：`wearos_wff_apk` / `wearos_wff_aab` / `garmin_iq` / `garmin_prg`
  - `target_devices`（JSON 列表，例如 `["fenix847mm", "venu3", "fr265"]`）
  - `artifact`（`ForeignKey` 指向 `assets.Asset`，编译完成后直接入私桶并计算 SHA-256）
  - `validation_token`（TextField，供 Wear OS Watch Face Push 消费）
  - `diagnostics`（JSONField，结构化记录每款目标机型的：估算内存占用、AOD 点亮像素比例、降级提示、编译器错误行）
  - `compiler_version`（字符串，记录 SDK/工具链版本以便复现）

### 3.3 沙箱安全与密钥管理

1. **零任意代码执行**：前端和 API 只接收严格符合 `cff.schema.json` 的 JSON；Monkey C 代码与 WFF XML 全部由服务端静态 Jinja2 模板 + 白名单 AST 拼接生成，杜绝脚本注入。
2. **进程隔离**：`monkeybrains.jar` 和 `aapt2` 在独立临时目录运行，设置单任务硬超时（默认 90 秒）、JVM `-Xmx1024m` 内存上限，结束后彻底清理临时目录。
3. **签名密钥与发行归属分级**：
   - **开发/真机自测签名**：平台内置临时 Debug Key 生成侧载测试包（Garmin `.prg` / Wear OS debug `.apk`），供作者真机实拍验收。
   - **Wear OS & Garmin 正式发布（平台主体统一签名与分账）**：
     - 正式包统一使用 **Coowatch 平台主体密钥**签名（通过 Railway Secret / KMS 在编译运行时注入内存或只读临时文件，绝不落盘进镜像或日志），上架至 Coowatch 官方 Google Play / Connect IQ Store 开发者账号，后续按签署快照中的共创基点自动结算分账。
     - 注意 Google 强制要求：**Watch Face Push 推送表盘的签名密钥必须与宿主市场 App 的签名密钥严格分离**，需准备两套平台 Keystore（`WEAROS_STORE_KEYSTORE` 与 `WEAROS_PUSH_WF_KEYSTORE`），Garmin 准备 `GARMIN_DEVELOPER_KEY_DER`。
   - **不支持外部市场的 OS（华为 / Apple 等封闭生态）**：
     - 保留并扩展“作者导出”通道：主理人在通过许可检查后可导出规范化制作素材包 / 未签名工程包，由合资格独立作者使用自有官方开发者账号上架，并在 Coowatch 内登记回执与实测完成渠道核验。

---

## 四、两大目标平台编译器核心实现

### 4.1 Wear OS 编译器（`WearOsWffEmitter`）

1. **输入检查与资源预处理**：
   - 以 `450×450` 为逻辑画布基准，按目标尺寸裁切/压缩图层图像，输出 WebP/PNG（移除 EXIF，限制单包资源体积符合 WFF 内存上限）。
2. **WFF XML 生成**：
   - 生成符合 WFF v2/v4 规范的 `res/raw/watchface.xml`，将 Phase 5 锁定的 6 类核心图层依次映射为 `<Scene>` 下的 `<PartImage>`、`<DigitalClock>`、`<AnalogClock>`、`<PartText>` 与 `<PartDraw>`（`<ComplicationSlot>` 与复杂动画在 Phase 7+ 接入）。
   - 生成 `<Ambient>` 变体或利用 `<Variant mode="AMBIENT" target="alpha" value="0" />` 控制 AOD 隐藏非必要图层，并校验 AOD 点亮面积。
   - 生成 `AndroidManifest.xml`：强制 `android:hasCode="false"`、`minSdkVersion="33"`（若面向 Watch Face Push 则按要求配置 `36` / 对应 API 等级），声明 `<property android:name="com.google.wear.watchface.format.version" ... />`。
3. **构建、签名与官方校验**：
   - 执行 `aapt2 compile` → `aapt2 link` → `zipalign -p 4` → `apksigner sign`。
   - 调用 `java -jar validator-push-cli.jar --apk_path=... --package_name=<host_pkg>`：
     - 校验失败则提取结构化错误写入 `Build.diagnostics`，任务标为 `failed`；
     - 校验通过则捕获 `validationToken` 写入 `Build.validation_token`，同时把 `.apk` 写入 R2 私有桶并创建 `Asset`（`kind="wearos"`）。
4. **资产校验扩展**：在 [services.py](../backend/apps/assets/services.py#L60) 中补充 `wearos`（校验 ZIP 内含 `AndroidManifest.xml` 与 `res/raw/watchface.xml`）和 `garmin`（校验 `.iq` ZIP 内含 `manifest.xml`）。

### 4.2 Garmin 编译器（`GarminCiqEmitter`）

Garmin 是跨端编译真正的工程壁垒所在，核心要解决**内存、字体、色彩、碎片化、烧屏**五个问题：

1. **目标设备分批与“分辨率桶”策略**
   - 不按单一设备逐一切图，而是把设备归入标准分辨率桶，在 `monkey.jungle` 中映射到共享资源目录：
     - **Tier 1（AMOLED 圆形主力，优先支持）**：
       - `round-454x454`（Fenix 8 47/51mm、Epix Pro 47/51mm、Venu 3、Forerunner 965）
       - `round-416x416`（Fenix 8 43mm、Epix Pro 42mm、Forerunner 265、Venu 2 Plus）
       - `round-390x390`（Venu 3S、Forerunner 165 / 265S）
     - **Tier 2（MIP 反射屏，后期扩展）**：
       - `round-260x260` / `round-280x280` / `round-240x240`（Fenix 7、Forerunner 255/955），启用 **64 色调色板量化 + 抖动算法**。
2. **BMFont 位图字体自动裁剪（省内存核心）**
   - Garmin 不支持任意加载完整 TTF 字体。编译器在构建期根据图层 `font`、`size` 和实际显示字符集（例如时间图层仅需 `0123456789:`，日期仅需 `0-9A-Za-z/-`，心率仅需 `0-9BPM `），用 `freetype` 动态光栅化生成最小化的 `.fnt` + 1-bit/4-bit `.png` 字符集图集，把单字体内存占用从数百 KB 压到几 KB。
3. **Monkey C 代码生成与运行时保护**
   - 由受控模板生成 `CoowatchView.mc`、`CoowatchApp.mc`：
     - **API 兼容守卫**：对 `Toybox.Weather`、`SensorHistory`、`getBodyBatteryHistory` 等高版本 API 自动生成 `if (Toybox has :Weather)` 运行时防御，避免老固件崩溃。
     - **AMOLED 防烧屏（Burn-In Protection）**：监听 `onEnterSleep()` / `onExitSleep()`，息屏时仅渲染 `aodVisible: true` 的图层，自动切换线框/降亮配色，并按分钟做 ±2px 像素偏移（Pixel Shift），满足 Garmin 商店审核对 AMOLED 常亮 ≤ 10% 亮像素的强制要求。
     - **低功耗绘制**：在 `onUpdate()` 中使用裁剪区（Clip）与离屏缓存（当内存允许时），减少每分钟全屏重绘耗电。
4. **无头编译与静态预检**
   - 预检阶段在服务端用 Pillow 渲染 AOD 帧，精确统计亮像素占比（超过 `10%` 直接给出阻断级 Error），并按目标设备内存配额累加位图 + 字体 + 字节码估算值（超过 85% 预警，超过 95% 阻断）。
   - 调用 `monkeybrains.jar`：
     - 调试/真机侧载：输出单机型 `.prg`（带 `-d <device>`）供主理人直接拷入 Garmin 手表 `/GARMIN/APPS/` 实测；
     - 正式上架：加 `-e`（Export）打包多设备 `.iq`，产出可一键绑定到 Coowatch 的 `Release` 并走后续真机实拍与签署流程。

---

## 五、分期推进路线图

建议划分为 **4 期（Phase 5 – Phase 8）**，每期 4–7 周，每期结束都有**可独立上线验证的业务产出**，随时可根据市场反馈调整后续投入：

```mermaid
flowchart LR
    P5["Phase 5 (4-6周)<br/>CFF v2 升级 + 编译基础设施<br/>+ Wear OS WFF 出包"]
    P6["Phase 6 (5-7周)<br/>Garmin AMOLED 主流圆屏<br/>云端编译 + Connect IQ 发行"]
    P7["Phase 7 (4-6周)<br/>跨端主干同步 + Garmin MIP<br/>+ 华为自动出包探索"]
    P8["Phase 8 (6-8周)<br/>Wear OS 6 Watch Face Push<br/>独立表盘市场客户端与订阅"]

    P5 --> P6 --> P7 --> P8
```

### Phase 5（第 1 期，4–6 周）：CFF v2 基座 + 云端编译管线 + Wear OS WFF 闭环

- **目标**：完成跨平台底层抽象，跑通 **“Coowatch 设计 → 一键编译 Wear OS WFF APK/AAB → Google Play 上架”**。
- **核心交付**：
  1. **平台与配置扩展**：[settings.py](../backend/config/settings.py#L134) 增加 `wearos`（以及预留 `garmin`）开关；[geometry.json](../backend/apps/studio/geometry.json) 增加 `wearos-round-450` 规格。
  2. **CFF v2 协议与前端编辑器**：升级 [cff.schema.json](../backend/apps/studio/cff.schema.json) 锁定支持 6 类核心组件（`image`、`time`、`date`、`hand`、`metric` 基础健康/电量、`arc`）与 `aod`；`Face.vue` 支持新组件实时渲染与 **常亮/AOD 预览模式切换**。
  3. **编译基础设施（含 Railway `compiler` 服务）**：新增 `apps.compiler`（`Build` 模型与 API）、`worker --queue compile`、`Dockerfile.compiler`（含 `aapt2` / `apksigner` / `validator-push-cli`）及 Railway 独立服务配置与 R2 工具链拉取脚本。
  4. **Wear OS 编译器与平台签名闭环**：实现 `WearOsWffEmitter`，支持测试签名 APK 下载供真机验证、以及 Coowatch 平台主体正式签名 AAB/APK 自动登记为 `Release` 终包（同步留存 `validation_token` 备 Phase 8 复用）。
- **里程碑验收**：用 Coowatch 设计并编译 3–5 款含数据组件与 AOD 的表盘，全部一次通过 `validator-push-cli` 校验，由 Coowatch 平台账号在 Google Play 审核通过上线。

### Phase 6（第 2 期，5–7 周）：Garmin Connect IQ（AMOLED 主流圆屏）编译与发行闭环

- **目标**：跑通 **“同一份 CFF v2 派生到 Garmin → 云端编译 `.prg`/`.iq` → Connect IQ Store 上架与分账”**。
- **核心交付**：
  1. **Garmin 编译环境**：在 `Dockerfile.compiler` 私有镜像中集成 Connect IQ SDK 与 Tier 1 AMOLED 8–10 款主流圆屏设备定义。
  2. **`GarminCiqEmitter` 实现**：BMFont 动态字符子集裁剪、分辨率桶 `monkey.jungle` 生成、Monkey C 模板渲染器、AMOLED 息屏像素位移与 API 兼容守卫。
  3. **自动化预检**：编译期自动输出**各机型内存预算报告**与 **AOD 亮像素占比（≤ 10%）**，直接接入现有 `Inspection` 预检流程。
  4. **渠道与财务适配**：`catalog` 增加 `garmin` 发行核验（Connect IQ App UUID + 商店回执）；`finance` 增加 `garmin-v1` CSV 报表导入模板（兼容 Garmin 官方 15% 抽成后的净额结算及 48 小时退款窗口）。
- **里程碑验收**：同一设计派生到 Garmin 后，人工微调时间控制在 **15 分钟以内**；生成的 `.prg` 在至少 2 款真机（如 Fenix / Forerunner / Venu）流畅运行无内存溢出；`.iq` 成功提交并通过 Garmin Connect IQ Store 审核。

### Phase 7（第 3 期，4–6 周）：跨端联动提效 + Garmin MIP 反射屏扩围

- **目标**：放大跨平台效率红利，把 Garmin 覆盖面从 AMOLED 扩展到海量存量 MIP 运动表。
- **核心交付**：
  1. **跨端主干同步（Master Sync）**：前端支持“从主变体同步更新到其他平台”的三方差异对比视图，只同步改动图层、保留目标端覆写；并排展示 Wear OS / Garmin / 华为三端实时模拟效果。
  2. **Garmin MIP 引擎适配**：增加 64 色/16 色自动调色板量化与抖动管线、低内存精简渲染模式（自动关闭大背景或转为低色深资源），覆盖 Fenix 7 / Forerunner 255 / 955 等畅销 MIP 机型。
  3. **进阶表达能力与封闭生态导出增强**：按需解锁 `complication` 开放槽、轻量帧动画/表达式子集；增强华为/Apple 等不支持外部市场 OS 的**一键导出制作工程包**体验，供独立作者用自有账号高效上架；扩展 `DeviceTest` 支持多机型批量勾选实测。
- **里程碑验收**：单款表盘同时覆盖 Wear OS + Garmin（AMOLED + MIP 15+ 机型），编译成功率 ≥ 98%，跨端适配总耗时较手工开发降低 70%+。

### Phase 8（第 4 期，6–8 周）：Wear OS 6 独立表盘市场客户端（Watch Face Push）

- **目标**：在验证完供给侧（设计数量、跨端编译质量、海外付费转化）后，推出自有 C 端分发闭环，承接订阅制复利。
- **核心交付**：
  1. **后端分发与订阅 API**：基于已审核通过的 `Catalog` + `Build`（含已校验 WFF APK 与 `validationToken`），提供移动端表盘目录、分类搜索、预览图、订阅鉴权与签名 APK 安全下载接口。
  2. **Android 手机端 + Wear OS 6 手表端伴侣 App**（新建独立移动端仓库，Kotlin + Jetpack Compose）：
     - 集成 `androidx.wear.watchfacepush:watchfacepush` 与 `PUSH_WATCH_FACES` 权限；
     - 围绕 **1 Slot 槽位限制**设计“我的表盘收藏夹 + 一键切换/覆写推送”体验；
     - 接入 Google Play Billing（月/年订阅 + 精选单买），与后端 `finance` 实时同步订单并按共创份额自动计算设计师分成。
  3. **AI 定制直推玩法**：将 Coowatch 现有 AI 图像生成能力开放给 C 端会员——手机端输入提示词生成背景 → 云端异步编译为个人专属 WFF APK + 签发 `validationToken` → 10 秒内推送到手表生效。
- **里程碑验收**：伴侣 App 通过 Google Play 手机端与 Wear OS 端双审核，完成端到端“订阅 → 选款/AI 生成 → 推送上表 → 创作者分账”闭环。

---

## 六、关键风险与应对预案

| 风险点 | 潜在影响 | 应对措施 |
| :--- | :--- | :--- |
| **Garmin 内存超限 / 真机闪退** | 老款或低内存机型运行时崩溃被商店拒审 | 严格分层（Phase 6 只做高内存 AMOLED 机型）；强制 BMFont 字符子集裁剪；编译期计算静态内存预算并设 85%/95% 阈值拦截 |
| **Wear OS WFF / Push 规范迭代** | `validator-push-cli` 升级导致旧 token 失效 | `Build` 记录 `compiler_version`，支持后台对线上目录批量触发无感重编与重新签发 `validationToken` |
| **跨端版权与素材侵权** | Google Play / Garmin 商店连坐封号 | 沿用并强化 Coowatch 现有 `License`（商用/改编/地区/期限）硬门禁，编译任务启动前强制复核所有引用素材许可有效性 |
| **编译队列阻塞与成本** | 并发编译耗尽 CPU/内存影响 Web 服务 | 编译 Worker 独立容器部署，与 Web/轻量 Worker 物理隔离；引入项目级并发限流与编译缓存（按 `CFF digest + compiler_version` 命中复用） |
| **过早开发移动端沉没成本** | 供给和转化未验证就重投入原生 App | 将移动端放在 **Phase 8**，前两期先通过 Google Play 单卖与 Garmin Connect IQ Store 低成本验证真实付费数据 |

---

## 七、已确认的架构决策汇总

| 决策项 | 最终确定结论 | 对后续实施的直接约束 |
| :--- | :--- | :--- |
| **Phase 5 组件边界** | 锁定 **6 类核心组件**（`image`、`time`、`date`、`hand`、`metric` 基础健康/电量、`arc`）+ `aod` | 复杂动画、自定义表达式与 `complication` 开放槽后置到 Phase 7+，保证首期编译器高质量闭环 |
| **签名与发行模式** | **Wear OS / Garmin**：Coowatch 平台主体统一签名上架并分账；**封闭生态（华为/Apple 等）**：导出包/工程供独立作者用自有账号上架 | 后端仅托管平台自有 Keystore / `developer_key.der`（不托管作者私钥，降低安全与合规面）；封闭生态复用现有导出与主理人许可门禁 |
| **线上编译部署（Railway）** | 在 Railway 同项目下新增独立 **`compiler` 服务** + Persistent Volume + **私有 R2 托管 Garmin SDK 工具链** | Web/轻量 Worker 镜像保持精简；不公开分发 Garmin SDK 镜像；编译并发与内存物理隔离 |

> [!NOTE]
> 以上核心边界已全部锁定。如需立即启动 **Phase 5**，下一步可直接进入代码仓库实施设计（拆分数据库迁移、`cff.schema.json` v2 规范、前端编辑器改造与 `apps.compiler` / `Dockerfile.compiler` 脚手架）。
