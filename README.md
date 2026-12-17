# 库存管理系统

一个面向小团队的 Windows 库存管理工具。主机集中保存数据，局域网内的电脑和手机通过浏览器使用。此仓库为通用版本，首次启动创建空库存和管理员账号。

## 功能

- 管理商品、批次、库位、库存状态和入出库记录，支持低库存与到期提醒。
- 支持合格品、样品和不合格品仓库之间划转，管理客户、发货单和签收附件。
- 预览及导出送货单，支持 PDF 和可编辑 Word；提供备份、恢复和账号权限。
- 本地 SQLite 数据库由主机集中读写，浏览器连接服务端，不需要分别同步数据库文件。

## 运行

在 [Releases](https://github.com/Sniper-WHL/inventory-management/releases) 下载 Windows 服务端和使用说明。将它们放在同一个可写文件夹，启动程序并创建管理员；其余步骤见 [使用说明](使用说明.txt)。

**网络限制：**服务使用未加密的 HTTP。账号密码和业务数据可能被同一网络中的其他人截获。只在可信的隔离内网使用，不要直接暴露到公网。

首次使用请先用虚构数据核对工作流程。系统不附带真实库存、客户、账号、合同或备份；请自行维护和验证备份。此软件为开源试用工具，不能替代针对实际业务或法规要求的验证。

当前版本需要人工核对入库日期与生产日期的先后关系：程序可能接受早于生产日期的入库日期。补录历史入库会增加当前库存，若数量已计入盘点，请避免重复录入。多人同时更改客户资料时，重新打开发货窗口以取得最新地址；发货地址请控制在 1000 字以内。

## 从源码运行

需要 Windows、Python 3.12 和 Tk 支持。在项目目录执行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements-server.txt
.\.venv\Scripts\python inventory_server.py
```

首次运行按窗口提示创建主机。要生成 EXE，请安装打包依赖并运行 `python build_server_exe.py`，结果位于 `dist/`；使用说明会复制到同一目录。

## 测试

```powershell
.\.venv\Scripts\python -m pip install -r requirements-test.txt
.\.venv\Scripts\python run_tests.py
node test_dashboard.js
node test_column_order.js
node test_http_request_id.js
node test_shipment_picker.js
node test_view_refresh.js
```

测试使用虚构数据。`testdata/` 只包含用于迁移验证的虚构 SQL 样本，不包含真实数据库文件。

## 许可

程序源代码采用 [MIT License](LICENSE)。`assets/fonts/` 内的 Noto Sans SC 字体单独采用 SIL Open Font License 1.1，许可文本随字体附带。
