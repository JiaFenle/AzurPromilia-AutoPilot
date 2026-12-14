# 参与开发

> **分支规范（提交 PR 前必看）**：所有功能开发与问题修复请**基于 `dev` 分支切出新分支**，并将 Pull Request 的目标分支（base branch）设为 **`dev`**。`main` 分支仅用于正式发版，不直接接收外部 PR。

当前为开发预览。提交问题前请查看 [README](README.md) 与 [已有 Issues](https://github.com/xeKapw/AzurPromilia-AutoPilot/issues)，说明使用版本、Windows/分辨率、操作步骤、期望与实际结果；日志和截图先去除令牌、账号、本机路径等私人信息。

代码遵循项目AGPL-3.0-only，第三方内容保留原许可和署名。仅提交你有权提交的内容；不要提交游戏资源、他人模型、用户数据或未经许可的图像。提交补丁不自动解决此前未知的来源问题，不要求额外转让版权。

默认开发使用MockRuntime，离线测试使用临时目录、单线程和限内存；不要因测试方便移除Host/令牌/输入安全门或降低证据资格。行为变化应独立记录、可回退，有实际证据再扩大结论。模块入口与离线检查方法见 [开发指南](docs/DEVELOPMENT.md)。

采用Python 3.12与锁文件重建依赖；前端按package.json要求使用Node，npm ci后执行类型检查、lint、构建及相关测试。不要提交node_modules、venv、构建输出、配置、记录或凭据。

请向 [项目仓库](https://github.com/xeKapw/AzurPromilia-AutoPilot) 提交 Issue 或 Pull Request；安全问题请先阅读 [SECURITY.md](SECURITY.md)，不要在公开反馈中附带敏感信息。
