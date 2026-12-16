# FastPy

FastPy 启动后，命令、剪贴板脚本和它们导入的模块都可以直接使用全局 `f`，例如 `f.show("Hello")`。已有的 `import f` 仍然有效。独立启动的 Python 进程仍需自行导入。

[FastGoTo 官网](https://fastgoto.com) · [配置 Python 环境](#环境准备与启动)

下面说明如何准备 Python 环境并在 FastGoTo 中启用本项目。

## 环境准备与启动

使用 Windows 64 位标准 Python 3.11 和内置 `venv`，无需安装 Conda。

在项目根目录运行 PowerShell：

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe fast.py
```

- 如果没有 `py` 启动器，用 Python 3.11 的 `python.exe` 替换第一行的 `py -3.11`。
- 每台机器都应独立创建 `.venv`，不要复制或提交虚拟环境目录。
- 在 FastGoTo 主程序设置中将 Python 项目目录指向本项目根目录。主程序默认直接启动 `.venv\Scripts\python.exe fast.py`，无需手动激活环境。
- 如需指定其他 venv 目录，可在 `dev.yml` 的 `env` 中配置（相对路径从项目根目录解析，未配置时默认 `.venv`）。
- FastPy 的消息服务需要 FastGoTo 主程序处于运行状态并允许此项目路径。
- IDE 的 Python 解释器也建议选择 `.venv\Scripts\python.exe`。
- `api/mysql_batch.py` 需要单独配置本地 MySQL 服务及连接参数。

## 按需安装功能依赖

默认的 `requirements.txt` 仅安装通信与基础脚本所需的 4 个直接依赖：`grpcio`、`protobuf`、`pydash`、`PyYAML`。已有环境无需卸载任何包，也无需变更 Python 版本。

图表与 SQL 示例仍保留；首次调用未安装依赖的功能时，会抛出 `ModuleNotFoundError` 并提示当前解释器对应的安装命令（不会自动安装）。若包已安装但存在二进制兼容或内部依赖错误，会保留原始异常与回溯，不会误报为“未安装”。

在项目根目录按需安装：

```powershell
# 三角函数、柱状图、饼图、散点图、堆叠直方图
.\.venv\Scripts\python.exe -m pip install -r requirements-charts.txt
# MySQL 示例（另需自行配置数据库）
.\.venv\Scripts\python.exe -m pip install -r requirements-mysql.txt
# 自定义脚本需要 OpenCV / Pillow 图像处理时
.\.venv\Scripts\python.exe -m pip install -r requirements-image.txt
# 一次性安装全部 10 个直接依赖
.\.venv\Scripts\python.exe -m pip install -r requirements-all.txt
```

- 可选清单保留原有的固定版本，不会自动升级 NumPy / Pandas 等库。
- NumPy 用于数组、三角函数与分类去重；Pandas 用于图表 CSV 读取、筛选和分组；Pillow 被 Matplotlib 依赖，已包含在图表清单中；OpenCV 目前无内置命令使用。
- 图表模块的 `np`、`pd`、`plt` 和 SQL 模块的 `pymysql` 别名采用按需惰性加载（首次读取时导入）。首次访问前 `vars(module)` 中不包含这些别名，依赖首次 `vars()` 枚举的动态脚本需自行验证。
- 部分图表示例仍从外部地址读取演示 CSV，请结合自身网络环境使用。

## 协议重新生成

FastPy 自带生成后的 `proto/bus_pb2.py` 和 `proto/bus_pb2_grpc.py`。重新生成时，使用与当前 FastGoTo 版本匹配的 `fastjs-runtime` 中的 `proto/bus.proto`。将 `fastjs-runtime` 放在 FastPy 的同级目录，再从 FastPy 根目录执行下面两条命令。

```powershell
.\.venv\Scripts\python.exe -m pip install grpcio-tools==1.83.0
.\.venv\Scripts\python.exe -m grpc_tools.protoc -I ..\fastjs-runtime\proto --python_out=proto --grpc_python_out=proto ..\fastjs-runtime\proto\bus.proto
```

生成后请将 `proto/bus_pb2_grpc.py` 中的 `import bus_pb2 as bus__pb2` 改为 `from . import bus_pb2 as bus__pb2`，以保持包内相对导入。

## 脚本数据隔离与持久化

Python 公开接口 `f.db` 在每次调用时自动获取执行上下文，按持久脚本 ID 隔离 string / hash / list / set / zset、TTL、rename、keys / scan 和 clear，原有同步方法名、返回结构与 `publish` 消息传输均保持兼容。

- `delete` / `remove`、`clear` 仅作用于当前脚本；`clear` 的参数为字面前缀。
- 普通工具函数继承调用者归属，托管功能入口切换归属；脚本身份未知时访问会直接失败，不会回退到全局范围。
- 22 位 Base62、32 位十六进制和标准 UUID 格式会自动归一为同一标准小写 UUID（含连字符），不会重复生成新 ID。
- 存储复用与 JS 相同的 `script_store_records` / `script_store_revisions` 表，以 `(script_id, name)` 为联合主键。旧 `store_*` 全局数据不迁移、不改写；Host / 运行时内部仍使用 `utils.local_data`。

### 每日 / 每周自动 JSON 数据（`f.dataToday` / `f.dataWeek`）

`f.dataToday` 和 `f.dataWeek` 按本机时区的日历日期及周一起点自动管理 JSON 对象，对应键为 `__dataToday:YYYY-MM-DD` 与 `__dataWeek:YYYY-MM-DD`，TTL 分别为 3 天和 21 天。对象支持字典/属性访问及嵌套修改，约 1 秒后自动保存；可持久化值限于 JSON 支持的类型（对象、数组、字符串、数值、布尔值和 `null`），`datetime` 等对象需先转为字符串。

同一脚本在同一天内重复读取 `f.dataToday`，或在同一周内重复读取 `f.dataWeek`，都会取得同一个对象。已取得的对象保留原脚本和日期。跨日、跨周或切换脚本后，请重新读取对应入口以取得当前对象。

- `f.flushData(obj)`：立即保存并返回保存状态。
- `f.dataSaveState(obj)`：查看 `pending` / `saving` / `revision` / `error`。
- `f.retryDataSave(obj)`：重试失败的保存，同时保留未保存修改。
- `f.atomicDataUpdate(obj, updater)`：同步更新最新持久对象，回调须修改传入草稿或返回新字典（若同时修改活对象会报错并保留 pending 编辑）；存在未保存修改时须先处理。
- `f.db.atomic_update(name, updater)`（别名 `atomicUpdate`）：在 `BEGIN IMMEDIATE` 事务中同步读改写字符串；返回字符串或 `None`（删除）。

自动对象按 `revision` 执行 compare-and-set，跨进程冲突会报 `FAST_STORAGE_CONFLICT` 并保留 pending 修改，不会静默覆盖；删除或过期后的 revision 历史会被保留，防止重建后旧 revision 误通过校验。

自动数据保存和原子更新需要独立提交。在外层数据库事务中执行这些写入，或在更新回调中再次保存同一个自动对象，会报 `FAST_STORAGE_TRANSACTION`。失败时保留待保存的修改。

### 脚本身份补写与日志归属

- 无 ID 功能脚本首次读写存储时，会通过强认证的 `Exe.emit` 专用入口请求主程序持久写入 22 位 Base62 ID，核对提交回执与源码字节后再访问数据库；发现、导入、日志和配置浏览不会触发补 ID。安全边界详见主程序仓库的 `docs/python-script-identity.md`。
- `clipboardContent`、`runPyCmd` 与 `jsToPython` 在导入及调用时切换为目标脚本身份，完成后恢复调用者。
- `f.log`、`f.error` 自动携带已有脚本身份（未识别或缺 ID 时仍正常输出，不触发补 ID）；主程序文件日志会附加 `[scriptId=<原始ID>]` 前缀。

## 本地合成测试

仅打开临时 SQLite（通过 `FAST_DB_PATH` 指定），不启动服务：

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:SYNTHETIC_JS_ROOT = (Resolve-Path '..\fastjs-runtime').Path
.\.venv\Scripts\python.exe -X utf8 -B -m unittest discover -s test -p 'test_script_*.py' -v
```

共享 SQLite 测试还需要 Node.js 24 及同级 `fastjs-runtime` 中的 `script-db-store.js`、`script-period-data.js`；独立 Python 仓库可先运行其余合成测试。

2026-10-20 记录的 Windows 依赖验证使用 Python 3.11.4。基线和仅调整依赖的版本各通过 49 项检查，9 张绘图的 SHA256 与基线一致。两项需要相邻 JS 源码的集成检查当时跳过。全新 PyPI 安装遇到 TLS EOF，核心和完整环境的 `pip check` 使用已核验的固定版本依赖完成。

2026-10-11 的脚本存储验证覆盖源码集成和隔离测试。安装后的 Host、Node.js 和 Python 联调，以及真实数据库和剪贴板操作需要单独验收。
