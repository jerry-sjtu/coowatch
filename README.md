# Coowatch 表盘工作室

## Phase 4 · 退款、结算与试点复盘

升级前暂停写入并备份数据库和对象存储。在 backend 执行 `python manage.py migrate --noinput` 依次应用 finance.0003_phase4 和 finance.0004_settlement_review，再同步更新 Web、Worker 和前端。保留旧数据，历史销售的订单口径默认未知。开始冲销后回滚须暂停财务写入，旧版不能正确展示负向服务费和争议冻结。

1. 发行人按原 CSV 导入。退款使用独立来源编号、实际退款时间和负整数金额，不重复扣减已经净额处理的退款。独立复核员从原批次复制销售入账编号，在退款行选择服务费条款并记录依据。主体、发行账号、账套、币种、作品、地区或时间不匹配的行需人工核查。逐项余额限制冲销，服务费不退且作者可冲不足时暂停。结清全部剩余金额时必须退清剩余服务费。
2. 在「发行与收益 → 结算与争议」按发行人、权益人、币种和原销售账期核对。正式账逐项转待支付，责任人线下付款后上传脱敏 JPEG/PNG（1 MB 内），服务端转码后将凭证和摘要保存在私有数据库，收款人核对后确认。平台到账确认单独授予 staff 的 `finance.confirm_platform`。退款后，受影响的待支付项进入「退款待核对」，保留原金额。已按原金额转账时补传凭证，未转账时填写核实依据，之后才能按剩余金额重新发起付款。已支付金额保留，多付部分须线下追偿。本站不移动资金。
3. 成员或发行审核员登记证据编号后按整个项目冻结，包括站内交付、访客预览、提交、上线与结算。由项目外且非发起人的 `catalog.verify_submission` 审核员记录处理结果。所有争议结案后按当前许可和实测重新判断。渠道撤回另行处理，已下载副本无法追回。
4. `finance.review_batch` 复核员可查看北京时间自然月复盘并登记回访。只有经核实的外部订单计入订单数，汇总另列，排除模拟、自购、内部和全退。按销售月回溯全退，金额按交易发生月列示。共创统计要求同一签署版本至少两位已采纳贡献者签字。当前在售为查询时值。设备详情从选择实测组合开始，华为搜索和安装结果依赖自报。访谈成本按新增额登记，币种间不合并。

### 来源冲突与重试

- 已入账的销售或关联退款出现同来源不同数据时暂停该销售的结算。独立复核员取得渠道更正依据，确认原账正确后，在冲突行选择「核实并排除错报」。该行保留在原始报表，单列在重复或排除金额内。原账有误时保持冻结并人工核查，不得用此操作解除。
- 结算接口要求 `Idempotency-Key`，同一账号对同一分配重试相同请求返回首次结果，换内容必须换键。重试后刷新列表核对当前状态。
- 如使用过 Phase 4 初版，在恢复付款前核查已发生退款的历史转账。旧版已删除的待支付记录无法通过迁移重建。升级后重新生成恢复摘要，旧摘要仅用于对应旧版。

### 恢复演练

停写后在 backend 执行 `python manage.py verify_restore`，将输出的 SHA-256 和分账套、币种净额与备份一起保管。将同一时间点的数据库和私有对象恢复到隔离环境，关闭任务消费及外发，确认连接和桶指向副本，执行 `python manage.py verify_restore --expect <备份摘要>`。文件、签署、线上指针、原分配、冲销余额或付款凭证异常时命令失败。抽查付款凭证 → 分配 → 入账 → 来源批次及签署快照，再从原销售反查退款与付款。差异未清前保留原备份，暂停切换。

## Phase 3

Phase 3 增加「发行与收益」及永久分享页。华为试点采用合资格作者自行提交、运营核验后引导官方搜索。Apple 仅交付已复核的免费配置。本站不代登录渠道、不自动上架或打款。

## 从 Phase 3 初版升级

先备份数据库，暂停旧版写入，在新镜像执行一次 `python manage.py migrate --noinput`，再切换 Web 和 Worker。catalog 和 finance 各新增一个迁移。历史已复核但未过账的行会标为「已暂缓」，已过账明细保持原样。

- 华为审核时按回执填写实际生效时间。界面按浏览器本地时区输入，API 接收带时区的 `channel_start`。同主体、同作品连续换版时旧版结束时间默认等于新版生效时间，有空档时另填 `previous_end`。更换渠道作品或主体必须明确旧版结束时间。Apple 站内交付不受影响。
- 站内撤回立即关闭入口。审核员在发行记录中另行确认实际渠道结束时间。历史版本按回执补录起止时间，仍在线的版本只填开始时间。系统不会将站内审核时间自动填为渠道时间。时间缺失或待核验时，同主体、作品和地区的销售暂不自动匹配。若影响已有正式分配，须人工核查，系统不会自动改写账目。
- 已撤回且签署仍有效的版本可「按原条款重新送审」，填写新证据并重新核验。每次上架单独保存。主线、终包或实测已变化时仍须重新预检和签署。
- `POST /api/v1/imports` 仅接受明确的 JSON 布尔值 `simulation`，缺省时返回 400。按渠道、主体、账期和账本检查全部批次的来源编号，跨币种或金额、销售时间、作品、地区不一致时禁止入账。同一来源的暂缓对其他批次同步生效，须在原暂缓批次恢复复核，再单独确认入账。恢复不解除来源冲突。

华为试点统一按北京时间（UTC+8）确定销售账期。时间戳可使用其他偏移量。比如 12 月 1 日 00:05 UTC 和 11 月 30 日 19:05 UTC−5 属于同一时刻，均归入 12 月。升级前账期不符的未过账行请按正确账期重新导入，旧批次中的暂缓和已入账记录仍参与校验。系统不自动修改历史账单，已发生的重复入账需要人工核对。

## 从 Phase 2 升级

重新构建 Web 和 Worker 镜像，在新镜像执行一次 `python manage.py migrate --noinput`，再发布两个进程。新增 catalog、finance 表和二维码依赖。已有签署不会自动公开。继续使用原有私有桶及 OAuth 配置。

1. 运营核验主体身份、权属和渠道资格后，在 backend 执行下方命令。主体名须和签署快照完全一致，试点中同一主体统一名称并由同一账号负责。指定成员必须参加签署。撤销资格追加 `--revoke`，对外入口随即停用。若需永久撤回，请在工作台同步撤回并在渠道跟进。
2. 给独立审核账号设置 Django 的 is_staff 和相应权限。发行核验用 `catalog.verify_submission`，报表复核用 `finance.review_batch`，在 /admin/ 查看适配反馈用 `catalog.view_feedback`。不需要超级管理员权限。发行人和报表导入者不能自行复核。
3. 发行人从「发行审核」选取已签署候选，填写华为渠道作品 ID 及在售回执，或 Apple 配置登记编号及 Safari 实测依据。请只填写内部证据编号。审核员在原渠道和受控资料中核对主体、文件摘要、隐私、授权、实测及在售状态后确认。驳回后重新发起签署。审核通过才切换线上版本，旧版保留历史区间。
4. 打开「分享页」复制 /w/{slug}。访客按已测设备、系统和地区选择版本。华为按官方名称搜索，Apple 在 iPhone Safari 添加，桌面二维码指向同一页。下架后旧配置链接返回 410，帮助和反馈保留。平台开关和许可到期均会影响可用性。运营需持续核实渠道状态，无法确认在售时立即撤回。现有素材许可未单独授予背景下载权，公开页仅提供合成预览。

```bash
python manage.py publisher PROJECT_UUID USER_UUID '设计师' '核验记录编号' huawei
python manage.py publisher PROJECT_UUID USER_UUID '作者' '核验记录编号' apple
```

## 华为报表与账单

试点导入模板 huawei-v1 只接收 UTF-8 脱敏 CSV，每批一个主体、一个自然月和一个币种，最多 500 行。以下为模拟示例，请用实际生效区间内的时间、地区和渠道作品 ID 替换。不要上传个人信息或渠道凭据。

```csv
source_id,external_id,region,sold_at,net_minor
sale-001,HW001,CN,2026-12-17T16:08:00+08:00,1001
```

- sold_at 带时区，按北京时间（UTC+8）对应的自然月填账期，按 UTC 匹配已核验的渠道生效区间，含起点、不含终点。net_minor 为渠道可归属净额的整数最小单位。缺少时间、跨版本月汇总、无匹配及退款暂缓，需另行取证，不能直接按当前版本入账。
- 导入默认模拟。模拟与正式分别去重、分别查询，不提供转正功能。保留文件及解析摘要和脱敏字段，原件由渠道责任人保管。复核员独立核验文件 SHA-256 和各行归属后逐行确认。无稳定行号时先人工比对同主体同账期历史，再指定唯一来源编号。相同编号数据冲突时核查原件。
- 每行按冻结费率四舍五入，再按份额取整。余数从大到小补足，相同时按权益人 UUID 排序。「我的账单」按发行主体、账期和币种汇总，仅展示本人的分配和来源。退出项目后仍可查看。正式账可登记线下付款，模拟账仅支持试算。
- 真实渠道模板、苹果真机添加和 MySQL 并发切换需部署环境验收。内测前对公开预览和反馈接口配置入口限速。

## 设计与签署

Phase 2 面向受邀作者开放设计、协作和共同签署。沿用 Phase 1 的登录、终包登记、真机实测和华为试提交记录。签署只在项目内确认版本及条款，不会自动生成渠道终包、上架、收费或分账。

## Phase 2 修复版升级

[工作室架构与权限](docs/phase2-architecture.md) 记录前端实现、版本绑定和分页策略。

1. 先备份数据库。升级时暂停写入，运行一次 `python manage.py migrate --noinput`，然后用同一版本重启 Web 与 Worker。迁移保留旧终包、实测及签署历史，将没有设计绑定的签署标记为已失效，不自动推断历史对应关系。需要签署的设计请重新制作并登记终包、实测及签署。
2. 默认 `python manage.py worker` 并发消费三个队列。如需独立扩容，改成三条启动命令，分别附加 `--queue uploads`、`--queue generation`、`--queue checks`，确保三个队列都有消费者。
3. 原图和终包只允许主理人下载，搭档通过降采样图片编辑。禁改编素材不得跨端复制、裁切、移动或缩放。访客链接会随素材授权失效。

## 从 Phase 1 升级

用仓库根目录的 Dockerfile 重新构建 Web 与 Worker。发布前在新镜像中执行一次 `python manage.py migrate --noinput` 创建 studio 表，再用相同版本和配置启动两个服务。保留原 MySQL、私有桶、密钥和登录配置。旧项目首次进入设计页时初始化空白草稿，已有终包、实测记录继续可查，无法从终包反向恢复布局。Worker 现在还负责生成和预检，未启动时任务会排队。

## 两位作者试制流程

1. 主理人新建表盘，选择华为圆屏或 Apple 照片底版。两端独立保存 CFF v1 布局，可沿用另一端的背景并分别裁切。Apple 系统时间只读。画布按试点尺寸模拟，最终观感以实机为准。
2. 在「设计」上传 PNG、JPEG 或选择生成背景。作者登记来源、商用、改编、区域和期限，许可变更请重新上传。图片按原始分辨率转为去除元数据的 PNG。编辑时 IndexedDB 暂存，约一秒后按 ETag 同步。离线时保留已打开的草稿，重连后继续保存。发生版本冲突可对照两份草稿再选择。
3. 保存首个主线版本。已准入的搭档从「账号」复制 Coowatch ID，主理人在「版本与协作」生成定向邀请。邀请限本人使用一次，七天过期。只读链接只显示指定主线版本的合成缩略图，持有链接者可查看。两类链接都能撤回，撤回不影响已经接受邀请的成员。
4. 两位作者分别修改同一图层，主理人保存主线，搭档提交修改稿。刷新后选中修改稿，对照起始版和主线，逐项处理冲突与阻断评论。采纳和回滚均追加新版本。主理人可下载制作素材 ZIP，含 CFF 布局、主题背景、引用图片、许可清单和模拟预览。华为导出需商用许可。
5. 在「终包与实测」登记实际制作的文件并上传真机实拍。在「预检与签署」核对发行信息，运行预检。Worker 检查 08:08、11:11、23:59 与 28、31 日的六种组合，以及许可、阻断评论、文件摘要和最新实测。警告须说明放行理由。终包登记时绑定一个设计版本，更改主线后请登记新终包并重测。
6. 核对模拟与实拍差异。付费版份额合计 10000 基点，免费版全部为零，Apple 试点仅免费。各签署人逐一确认同一份 SHA-256 摘要，含零分成作者。更改分配后重新发起，旧签署保留但不再有效。更新主线、终包或最新实测后须重新预检及签署。

试制时为五款设计分别建项目，在每次提交时填写本次新增的人工适配分钟数。版本历史显示累计值。在 backend 运行 `python manage.py adaptation_report` 可按项目和平台输出 JSON，也可追加一个或多个项目 UUID 限定范围。统计包含提交过的修改稿，自动采纳与回滚不重复计时。默认零分钟表示没有填报耗时，测试数据不计入真实试制结果。

## 可选的图像生成服务

未设置 IMAGE_GATEWAY 时使用本地程序样图，便于验证队列和插入流程。接入外部服务时设置受信任的 HTTPS 网关地址 IMAGE_GATEWAY、密钥 IMAGE_API_KEY 和模型名 IMAGE_MODEL。浏览器明确同意后才允许发送提示词和所选候选图。密钥只在服务端使用。

- Worker 向网关发送 JSON POST，携带 Bearer 授权和以任务 UUID 为值的 Idempotency-Key。网关需要按键去重。
- 候选请求为 `{"model":"…","stage":"preview","prompt":"…","count":2}`。选图后发送 `stage=upscale`、`count=1`，附加 `candidate` 字段，值为候选 PNG 的 Base64。
- 返回 `{"images":["…"]}`，数组长度与 count 一致，元素为不带前缀的 PNG 或 JPEG Base64。候选压缩至最长边 512 像素以内，高清图短边至少 768 像素。完成后仅加入素材库，点击插入才修改画布。
- IMAGE_DAILY_LIMIT 默认每人每日 20 次，按 UTC 重置，候选和高清各算一次。明确未处理的拒绝响应使用 400、401、403 或 422，当天可重试，最多共三次。超时或外部结果不确定时任务进入 review，保留额度，按任务 ID 与服务方核账，系统不会自动重新扣费请求。

## 本地运行

使用 Python 3.12、Node 24 和 MySQL 8.4。在空库初始化时采用区分大小写的排序规则。

```sql
CREATE DATABASE coowatch CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs;
```

从仓库根目录构建。将 .env.example 中的数据库和 OAuth 变量注入进程，应用不会自动读取文件。开发时可设置 DEBUG=1 和 DB_ENGINE=sqlite 快速检查界面，事务与并发验收使用 MySQL。

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r backend/requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
cd backend
export DEBUG=1
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py runserver 127.0.0.1:8000
```

另开终端激活相同环境，在 backend 运行 `python manage.py worker`。访问 http://127.0.0.1:8000/ 。前端开发可用 `npm --prefix frontend run dev` 监听构建，刷新 Django 页面。必须配置至少一个提供方才能登录，未配置的按钮会禁用。

## 登录和内测名单

在各提供方注册完整同源回调地址。生产环境使用 HTTPS。Google 和 GitHub 使用各自的 Client ID、Client Secret。Apple 使用 Services ID 作为 APPLE_CLIENT_ID，另配 Team ID、Key ID 和 ES256 私钥（支持以字面量 `\n` 表示换行）。保持代理传递真实 Host 和协议，禁止在入口访问日志中记录 OAuth 参数、Cookie 或请求正文。

| 提供方 | 回调路径 | 预登记的 ID |
| --- | --- | --- |
| Google | /auth/google/callback | 经核验的 sub |
| Apple ID | /auth/apple/callback | 对应开发团队和服务的 sub |
| GitHub | /auth/github/callback | 数字用户 ID |

使用已独立核实的身份值，以下数字仅作示例。第一次获准登录时创建用户，带角色的首登会初始化《潮汐》并分配成员资格。省略角色则只准入，不分配项目。之后重新执行不会重置成员关系。项目角色不授予后台权限。

```bash
python manage.py admit github 123456 --name 小林 --role owner
python manage.py admit github 654321 --name 阿禾 --role creator
python manage.py admit github 654321 --revoke
```

撤销针对单个登录身份，对应会话在下一次请求时失效。停用整个用户使用 User.is_active，撤销项目权限移除 Member。已登录用户在账号页验证已有身份后 5 分钟内可绑定或解绑。解绑退出当前会话，保留原账号归属。只读后台使用相同登录，另需 is_staff 和 accounts.view_audit 权限。没有本地密码入口或默认管理员。

## Railway 与私有对象存储

从根目录 Dockerfile 构建同一镜像，运行两个服务并共享 MySQL 与私有桶。Web 用镜像默认命令，Worker 启动命令为 `python manage.py worker`。仅在一次性发布步骤执行 `python manage.py migrate --noinput`。健康检查使用 /healthz。生产环境设置随机 SECRET_KEY、实际 ALLOWED_HOSTS 和 DEBUG=0。仅当入口强制覆盖 X-Forwarded-Proto 且应用不直接对公网开放时使用 TRUST_HTTPS_PROXY=1。

- MySQL 连接读取 MYSQLHOST、MYSQLPORT、MYSQLDATABASE、MYSQLUSER、MYSQLPASSWORD。使用内部网络。MySQL 对 allauth 的 EmailAddress 条件唯一索引会给出 W036 警告。此版本不保存或使用该表登录，身份由 SocialAccount 的 provider 和 uid 唯一约束维护。
- R2 使用 S3_ENDPOINT、S3_BUCKET、S3_REGION=auto、AWS_ACCESS_KEY_ID 和 AWS_SECRET_ACCESS_KEY。关闭公共访问。对工作室的精确 Origin 允许 PUT 与 Content-Type，保留签名要求的 Content-Length。Web 需能签发 quarantine/ 写入并读取 private/，Worker 需要读取和删除隔离对象、写入私有对象及清理失效副本。对 quarantine/ 设置短期清理策略（例如一天）。未指定桶时使用 backend/private，仅适合两个进程共享持久文件系统的环境。
- 每件文件最大 32 MiB。直传凭证 5 分钟有效，完成登记窗口 15 分钟。校验任务有 3 分钟租约和最多 3 次尝试。支持 JPEG、PNG 以及根目录有 description.xml 的 HWT、含 face.json 的 watchface ZIP 样例。校验包含容器、标记文件、CRC 与大小限制，不能证明真机可安装。终包保留原字节和 SHA-256。照片会重编码并去除元数据，请预先遮盖可见隐私信息。
- HUAWEI_ENABLED=0 或 APPLE_ENABLED=0 可独立暂停平台，重启服务生效。保留历史记录和实拍，关闭对应终包上传、下载和新增登记。上线前验证 R2 CORS、两进程读写和权限撤销。

## 验收

在 backend 运行以下命令。测试使用独立测试库，需要测试环境建库权限。浏览器测试依赖已构建的前端，可用 CHROMIUM_PATH 指向已安装的可执行文件。

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test
python -m pip install playwright
python -m playwright install chromium
BROWSER_TESTS=1 python manage.py test --noinput
```

自动化使用模拟提供方、临时存储和合成文件。内测放行时需另行完成以下核验。

1. 三家分别完成首次登录、重复登录、取消和退出，在 iPhone Safari 检查 Apple 跨站回调。两位受邀成员能打开同一项目，非成员访问文件返回 404。
2. 华为上传实际 .hwt，核对包名和渠道名称，验证时间、日期及显示边界，登记设备、系统与实拍。由合资格发行人实际试提交，登记回执与报表可用字段。未取得报表时注明待取样。
3. Apple 登记系统导出的 .watchface，核对底版、依赖和隐私。在 iPhone Safari 打开该版本，记录手机及手表系统、添加结果和实拍。下载本身不会记为添加成功。
4. 更换终包时登记新版本，核验旧记录仍可追溯且实测未自动继承。逐一关闭平台，确认另一端可用。
