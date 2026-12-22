# 参与纸羽

老师可以直接在 Issues 中反馈，无需修改代码。每条反馈集中讨论一个问题。

## 认领开发或实测任务

[打开中文看板](https://edyeen.github.io/GradeDesk/tasks.html) · [新建任务](https://github.com/edyeen/GradeDesk/issues/new?template=task.md) · [查看合并请求](https://github.com/edyeen/GradeDesk/pulls)

| [待认领](https://github.com/edyeen/GradeDesk/issues?q=is%3Aissue+is%3Aopen+label%3A待认领) | [开发中](https://github.com/edyeen/GradeDesk/issues?q=is%3Aissue+is%3Aopen+label%3A开发中) | [待审核](https://github.com/edyeen/GradeDesk/issues?q=is%3Aissue+is%3Aopen+label%3A待审核) | [待实测](https://github.com/edyeen/GradeDesk/issues?q=is%3Aissue+is%3Aopen+label%3A待实测) | [已完成](https://github.com/edyeen/GradeDesk/issues?q=is%3Aissue+is%3Aclosed+label%3A已完成) |
|---|---|---|---|---|
| 选一项 | 说明范围 | 提交 PR | 记录结果 | 关闭任务 |

1. 优先看 P0。打开空闲任务，单独评论 **认领**。刷新后确认负责人是自己，再补充预计时间、涉及文件和设备。同一处已有老师修改时先协调。暂时没空可以单独评论 **交还**。
2. 从最新 main 建独立分支，一件事一个 PR。提交时写「关联 #任务号」，再到任务下单独评论 **待审核**。需返工时评论 **开发中**。只有负责人可用这些评论切换状态。
3. 扫描、打印、校准和跨平台改动请评论 **待实测**，写明系统、设备、纸型、单双面和实测结果。其他老师可直接补充匿名实测记录。全部验收通过再关闭任务。合并后清理分支，未验收的任务保持打开。

## 合并规则

- 每个 PR 都要通过后端和桌面两项 Windows 检查。非草稿请求 AI 审核，追加提交后重新检查。没有收到 AI 反馈时请人工补审。所有讨论解决后再合并。
- 有写权限的成员从本仓库提交小幅说明修改，仅涉及 README.md 或 docs/teachers/ 下的 Markdown，最多 5 个文件、增删合计不超过 100 行且无删除或重命名文件时，自动申请合并。其他说明改动由维护者处理。
- 界面和程序改动由另一位维护者批准后可使用自动合并。小窗口操作附截图或复现步骤。设备改动合并前须检查实测记录。判分、复核、名单、数据保存和打包由维护者逐项核对风险。
- 要删除旧功能、改架构或迁移数据，先开任务讨论影响和回退办法。发布版本由项目负责人决定。

## 评分规则与原创题目

请写明学段、学科、题型、题干、参考答案、可接受的其他答案、给分依据和例外情况。最好各提供一个应给分、应扣分、需教师判断的例子。请注明题目的来源和分享权限。

例如，英语默写的标准词是 seesaw，学生写成 see saw，某班按半分处理。请注明空格处理方式，以及遇到划改或两个独立答案时如何处理。

## 误判与设备问题

请提供软件版本、设备型号、纸型、单双面、操作步骤、实际结果和预期结果。涉及手写时只保留必要的匿名局部裁图，检查边缘、文件名和图片元数据。

请勿上传完整学生卷、名单、项目文件、学情库、密钥或含个人信息的日志。发现凭据泄漏时先撤销相关密钥，避免公开敏感细节。

## 提交代码

从 main 新建分支，针对单一问题提交修改和回归测试。提交合并请求时说明改动范围、复现方法和测试结果。涉及判分的修改请包含防止误放行的反例。

[设备适配反馈](https://edyeen.github.io/GradeDesk/#feedback) · [安全反馈](SECURITY.md)

## 学科规则与 AI 协作

初次贡献请先看 [AI 开发约定](AGENTS.md) 和 [学科包格式](subjects/README.md)。把 [共建助手](skills/gradedesk-contribute/SKILL.md) 交给本地 Agent 即可准备待审材料。请说明原作者和授权范围，保留第三方署名。不要上传含学生信息、模型密钥的材料。
