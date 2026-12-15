# 东方理工 LMS 助手 · 项目规则

Windows 桌面端只做「资料」区下载、下载管理与作业展示。章节留待后续版本。主仓库为 [DiYanYe/eitech-lms-helper](https://github.com/DiYanYe/eitech-lms-helper)，主分支为 `main`。发布和镜像操作沿用现有流程，发版前核对目标仓库与身份。

## 环境与命令

本机只用 Miniconda 的 `eitech-lms` 环境。在仓库根目录用 Windows PowerShell 5.1 即可运行离线检查。

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$py = 'C:\Users\DIYAN\scoop\persist\miniconda3\envs\eitech-lms\python.exe'
& $py -m unittest discover -s tests -v
& $py scripts\smoke_download_queue.py
& $py scripts\benchmark_sync.py
```

- 各模块用 `py_compile` 查语法，另查导入。桌面入口为 `& $py -m app.ui.main`。`scripts\verify_mvp.py` 和 `scripts\probe_*.py` 用真实账号，`--course` 匹配课程。`--no-download` 仍联网，`--max-files 0` 表示全部文件。
- 运行依赖锁定在 `requirements.txt`，构建依赖单列于 `requirements-dev.txt`。不要随意升级 DrissionPage 4.1.1.4。使用 `ChromiumOptions.set_argument()`。
- 先确认输出目录无用户数据，再用 `& $py -m PyInstaller --noconfirm 东方理工LMS助手.spec` 构建。保留 onedir、windowed、禁用 UPX 和随包说明复制。图标变动时运行 `& $py scripts\make_ico.py`。
- `app/config.py` 中 `BASE_DIR` 用于写入，打包后指向 exe 所在目录。素材从只读的 `ASSET_DIR` 加载。下载目录遵从用户选择。

## 不可突破的边界

- Cookie（包括 vc3）绝不打印、写日志或提交。登录缓存用 Windows DPAPI CurrentUser。授权参数、签名直链、原始 HTML 不写入目录快照。
- `data/`、`downloads/`、`docs/MVP验证报告.md`、`build/`、`dist/`、`.trae/` 永不提交。新增敏感目录先更新 `.gitignore`。分发只用无个人数据的干净构建目录。
- 只读访问。未关注课程不发起课程级请求。取消关注要停该课任务、清会话缓存，保留磁盘记录和文件。`isdown=0` 不下载，`tch-courseware` 只展示，不遍历、不下载。
- 真实请求统一经过 `ChaoxingSession`，保留 `config.REQUEST_DELAY` 的 1～3 秒随机等待。遇到 HTTP 412、403、429 立即停止整个会话，禁止自动重试。会话失效清队列并回登录页。
- 手动登录忽略本地缓存，必开浏览器，优先 Edge、回退 Chrome，使用独立配置目录。启动自动登录仅试本地缓存，不弹浏览器。

## 核心约束

- 平台适配以实测为准。区分三个授权参数。按层读取 `totalPages`，「当前页共 N 个」只代表本页。子层解析必须传 `parent_path`。旧版资料接口和 ananas 直链不可用。
- 上传时间首选 `li.dataBody_time_stu`，保留无年份原文与推定时间。cldisk 无可靠的 Last-Modified 或 ETag，请求文件时必须带 `Referer: https://mooc1.chaoxing.com/`。
- 保留网页目录层级，保存到 `下载根/课程名/相对路径`。不额外创建「资料」层，不自动搬移旧文件。
- `course_key` 为 `courseId|clazzId`。缓存和选课要隔离账号与班级，保留 `courses/selected`、`download/dir`、`close/action` 的迁移语义。
- `Catalog.snapshot` 仅供显示。展开用 `read_path`，下载用 `collect`，只复用当前会话的有效列表。禁止用磁盘快照授权下载或用 `fetch_tree` 阻塞首屏。
- SQLite 版本 2 的 `listings` 存分层快照，`file_index` 存路径索引，`downloads` 兼容旧记录。保留 `sqlite3.Row`。`TreeWorker.work()` 与 `DownloadWorker.work()` 在线程内各自创建并关闭 `Storage`，严禁跨线程复用连接。
- 文件决策集中在 `downloader._plan_action`。记录命中仍要查实物，大小近似值不能单独决定覆盖。保护本地修改，跨路径复用须同账号、匹配版本且校验 SHA-256。临时文件独占，提交前复查，更新用 `os.replace`。

## Qt 与界面

- 主窗口显式 `setCentralWidget`。`QUrl` 来自 QtCore，按钮组用 `setExclusive()`，居中布局两侧的 `addStretch()` 不传权重。
- 资料树由 `set_courses` 和 `set_layer` 渐进装载。`MaterialModel.selection` 是勾选规则的唯一来源，默认包含未展开目录，下载传规则副本。展开信号要过滤文件行。`CheckTree` 根据 `visualRect(first).x()` 区分箭头与勾选区。
- `DownloadPage` 合并重复任务、按序派发。`Batch.first` 用 `QPersistentModelIndex` 跟踪批次首行。`download_course` 按计划顺序回调，每个文件只结束一次。`all_finished` 后先 `wait()` 再换线程引用。
- 取消全部须停当前并清队列。停止接口用 `getattr` 探测。切换账号异步回收旧线程，仅在退出超时后才用 `terminate()` 兜底。
- 作业按未交、待批阅、已提交、其余状态分组。跨四列组头禁选且不能双击。资料页「浏览器打开」和双击作业直接调用系统浏览器。
- 沿用 `#92071C`、`#FDB837`、`#AAA9A1`，分别表示需行动、进行中、完成。复选框和滚动条显式设置 QSS。勾选图由 `%%CHECK%%` 替换为 `assets/check-white.svg` 的绝对路径。
- 卡片表头使用 `RoundedHeader.setMask` 保留圆角，列宽留白由 `QTreeView#MatTree::item` 内边距提供。独立冒烟复用 `app.ui.main.application()` 加载 `APP_QSS`。界面变更用 offscreen 与 `WA_DontShowOnScreen` 截图自检，中文字体另用 windows 平台核对。
- 托盘菜单保留 `FramelessWindowHint`、`NoDropShadowWindowHint` 和 `WA_TranslucentBackground`。课程菜单关闭后 300 毫秒内拦截重放点击。仅关闭按钮触发关闭偏好，托盘退出显式调用 `_teardown()` 和 `QApplication.quit()`。
- offscreen 退出时真实托盘可能触发 `0xC0000409`。测试中隔离托盘，保留断言及失败退出码，真实退出路径用 windows 平台核验。

## 文档入口

| 需要核对的内容 | 入口 |
| --- | --- |
| 用户流程、安装和升级 | [README](README.md) · [随包说明](使用说明.txt) |
| 数据模型、下载判定和打包 | [架构与维护](docs/架构与维护.md) · [构建与检查](docs/架构与维护.md#构建与检查) |
| 接口字段、签名、分页 | [接口实测文档](docs/接口实测文档.md) |
| 验证范围、界面基准与历史演示 | [验证与排障](docs/架构与维护.md#验证与排障) · [界面主题](app/ui/theme.py) |
