# Mac 证书测试包构建与验收

基于 [3.0.0-alpha.8](https://github.com/edyeen/GradeDesk/releases/tag/v3.0.0-alpha.8) 的 `d845d27497bd15fbaa68315ab1c4c2f994789fa6`，仅验证证书修复。保留该版本的模型协议与交互，单独使用 `GradeDesk-CA-Test` 和 `com.gradedesk.desktop.catest`。使用修复提交 `6719642` 的应用代码，不改正式版更新清单。

## 独立预览分支

仅在 `release/mac-desktop-ca-preview` 分支推送或手动选择该分支时运行本分支的 Mac 工作流。使用 `macos-26` 并检查原生 arm64。保留只读仓库权限，不使用发布密钥，不创建 Release。请勿将此专用工作流合入主线。

工作流通过 `--ca-test` 构建，用本机临时签名，未经 Apple 公证。校验并只读挂载复核后，工件只含下述独立 DMG 和同名 `.sha256` 文件，保留 7 天。公开仓库的工件与日志可能公开可见，禁止放入个人配置、真实作业或内部交接材料。

分发前从同一次成功构建下载工件，核对分支和提交，在解压目录运行 `shasum -a 256 -c GradeDesk-CA-Test_3.0.0-alpha.8_aarch64.dmg.sha256`。只使用新产物，另行标为自愿测试预发布，勿标最新正式版。保留未公证提示，说明真实百炼和重启验收进度。

## 构建人员操作

用 Apple 芯片 Mac 的原生 arm64 终端，在本次源码的全新副本根目录运行。基线构建机为 macOS 15，使用 Python 3.12、Node 22、pnpm 11、稳定版 Rust、Xcode 命令行工具和 OpenSSL。首次准备依赖和 OCR 模型需要网络。脚本会重建副本内的打包输出和后端资源目录，不在教师日常工作目录执行。

```bash
set -e
test "$(uname -sm)" = "Darwin arm64"
command -v openssl
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt pyinstaller==6.16.0
.venv/bin/python -m unittest discover -s tests -p 'test_model*.py' -v
.venv/bin/python -m unittest discover -s tests -p 'test_mac_ca_package.py' -v
(cd desktop && pnpm install --frozen-lockfile && pnpm test)
bash -n Build_Desktop_Mac.sh
bash Build_Desktop_Mac.sh --ca-test
```

检查回环 TLS 测试实际执行且通过。成功时磁盘镜像位于 `desktop/src-tauri/target/release/bundle/dmg/GradeDesk-CA-Test_3.0.0-alpha.8_aarch64.dmg`。记录终端输出的 SHA-256，并与交付副本重新计算的值核对。普通构建和 `--fast` 均不能代替此项验收。

## 防止误判

- 打包时从 [certifi](https://pypi.org/project/certifi/) 取证书，放入后端的 `_internal/certifi/cacert.pem`。Mac 冻结后端根据 [PyInstaller 运行目录](https://pyinstaller.org/en/stable/runtime-information.html) 动态查找。所有模型 HTTPS 请求通过 [Python 默认验证上下文](https://docs.python.org/3.12/library/ssl.html#ssl.create_default_context) 验证证书链与主机名，禁止携带凭据跳转。没有固定应用路径。
- 可加载的绝对路径 `SSL_CERT_FILE` 优先，保留 `SSL_CERT_DIR` 中的有效绝对目录。失效的文件路径回到随包证书。实际握手失败后不会改信另一套证书重试。模型中心仅显示来源类别，修改外部配置后需退出应用再启动。
- 自检对打包后的后端和最终签名应用各执行一次。检查 CA 与构建环境的 certifi 字节一致，使用临时主目录和工作目录，仅清除子进程继承的 CA 设置，核对回环服务、数据目录及证书来源。镜像生成前验证临时签名、应用标识和双端可执行文件的 arm64 架构。完成后执行 `hdiutil verify`。
- 测试版使用 `~/Library/Application Support/com.gradedesk.desktop.catest/GradeDesk/`，配置路径决定独立钥匙串账户。普通版仍用原目录。以前使用过同名测试版的账号可能保留原有测试配置，勿在测试版打开真实作业。
- 双击图标和重启验收按 [教师测试说明](MAC_CA_TEST.md) 执行。现有账号即可参加。旧登录项可能注入证书变量，自定义证书、外部设置提示与纯内置证书分开统计。无需修改登录项、证书、代理或系统防护。百炼结果单列，其他服务的成功不替代百炼专项验收。
- 记录首次启动、完全退出再开和系统重启后各自的结果。自检仅验证加载与隔离，模拟服务不证明真实百炼账号、网络、视觉识别或评分可用。下载件未经 Apple 公证，须另外记录实际访达启动结果。
