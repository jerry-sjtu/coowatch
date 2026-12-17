# Coowatch 表盘工作室

Phase 1 面向《潮汐》邀请内测。主理人和搭档可以登记华为与 Apple 终包、上传实拍并追加实测记录。主理人还可登记华为发行主体核验、试提交回执及脱敏报表取样情况。记录仅在项目内可见，不会触发渠道提交、公开发行、收费或分账。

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
