# KT3 —— 连接 arch-13 跑模拟器的小工具

> 一句话：**本机连上 VPN 后，直接 SSH 到 arch-13 跑模拟器，无需华为云桌面 / ETX。**

`kt3.py` 是一个跨平台（Windows / macOS / Linux）的 Python 命令行工具，基于 `paramiko + scp`，
帮你把代码上传到实验机 arch-13、在上面跑模拟器、再把结果取回本地。每个人用**自己**的账号登录，
互不影响。

---

## 1. 连接模型

```
   本机 (你的电脑)
      │
      │  ① 打开 EasyConnect（深信服）VPN
      │     手动输入：VPN 账号 / 密码 + 图形验证码（验证码必须人工输入，无法脚本化）
      ▼
   深信服 VPN  ns.smart-core.cn:440
      │
      │  VPN 打通实验室内网，于是可以——
      ▼
   ② 直连  ssh / scp  →  arch-13  (192.10.100.37:22)
      │
      ├─ 上传：kt3.py upload / sync   （本地代码 → arch-13 工作目录）
      ├─ 运行：kt3.py run             （在工作目录里跑模拟器）
      └─ 取回：kt3.py download        （结果文件 → 本地）
```

> 重点：VPN 已经把内网路由打通，所以**不需要**华为云桌面、ETX 这些图形跳板。
> （只有当你的 VPN 没有直连 arch-13 的权限时，才需要走附录里的图形后备路径。）

---

## 2. 前置准备（每台电脑做一次）

1. **安装 EasyConnect（深信服）客户端**：到深信服官网下载对应系统版本并安装。
2. **安装 Python 3**：建议 3.8 及以上；安装时勾选 “Add Python to PATH”。
3. **安装依赖**：在本项目目录下执行

   ```bash
   pip install -r requirements.txt
   ```

   （会安装 `paramiko` 和 `scp` 两个库。）

---

## 3. 首次使用：生成个人配置

```bash
python kt3.py setup
```

按提示逐项填写**你自己**的信息（VPN 账号/密码、arch-13 账号/密码、arch-13 工作目录；
图形后备账号可留空）。填完会在脚本同目录生成 `config.json`。

- 输入密码时不会回显，也**绝不会**显示已有密码原文。
- `config.json` **包含密码**，已被 `.gitignore` 忽略，**请勿提交**。
- 如果 `config.json` 已存在，`setup` 会先问你是否覆盖；已填的值可直接回车保留。

---

## 4. 每次使用：三步走

1. **连 VPN**：打开 EasyConnect，用你自己的 VPN 账号登录（**验证码手动输入**）。
2. **确认连通**：

   ```bash
   python kt3.py check
   ```

   - 若提示“无法连接 arch-13…请先打开 EasyConnect 登录”，说明 VPN 还没连上，回到第 1 步。
   - 若显示主机名包含 `arch-13` 且提示“连接成功”，即可继续。

3. **跑流程**：上传 → 运行 → 取结果。示例：

   ```bash
   # 示例 1：把本地的 risc_nn_riscv 整个目录递归上传到你的工作目录
   python kt3.py sync ./risc_nn_riscv

   # 示例 2：在工作目录里运行模拟器（输出会实时打印）
   python kt3.py run "make run"

   # 上传/下载单个文件
   python kt3.py upload ./input.bin            # 默认传到 工作目录/input.bin
   python kt3.py download result.txt ./result.txt
   ```

### 全部命令一览

| 命令 | 作用 |
| --- | --- |
| `python kt3.py setup` | 交互式生成 / 修改 `config.json` |
| `python kt3.py check` | 检查 VPN/SSH 是否连通 |
| `python kt3.py exec "<命令>"` | 在 arch-13 直接执行命令（**不**自动 cd） |
| `python kt3.py run "<命令>"` | 先 `cd` 到工作目录再执行（跑模拟器常用，输出实时打印） |
| `python kt3.py upload <本地> [远端]` | 上传单个文件（远端默认 = 工作目录/同名文件） |
| `python kt3.py download <远端> <本地>` | 下载单个文件 |
| `python kt3.py sync <本地目录> [子目录]` | 递归上传整个目录到 工作目录(/子目录) |

---

## 5. 个性化项 vs 公共项

| 类型 | 字段 | 说明 |
| --- | --- | --- |
| **公共项**（同一份，已预填，一般不用改） | `shared.vpn_server` | VPN 服务器 `https://ns.smart-core.cn:440` |
| | `shared.arch13_host` / `shared.arch13_port` | arch-13 地址 `192.10.100.37` / 端口 `22` |
| | `shared.cloud_desktop_url` | 华为云桌面 `https://192.17.7.17`（后备用） |
| | `shared.etx_url` | ETX `http://192.17.10.10:8080/etx/`（后备用） |
| **个性化项**（每人不同，必须填） | `vpn.username` / `vpn.password` | 你的 VPN 账号 / 密码 |
| | `arch13.username` / `arch13.password` | 你的 arch-13 账号 / 密码（通常与 ETX/云桌面相同） |
| | `arch13.work_dir` | 你在 arch-13 上的工作目录，例如 `/project/home/<账号>/.../risc_nn_riscv` |
| **可选后备项**（直连可用时留空即可） | `gui_fallback_optional.*` | 华为云桌面 / ETX 账号密码，见附录 |

---

## 6. 安全提示（重要）

- `config.json` **含明文密码**，已写入 `.gitignore`，**切勿提交**到 Git。要分享配置时，请只分享
  `config.example.json`（模板，不含真实密码）。
- 本仓库包含**实验室内网地址**，建议把仓库设为 **私有（Private）**，不要公开。
- 本工具只用 `config.json` 里的密码登录（已关闭 `look_for_keys` / `allow_agent`），不会误用你本机的其它密钥。
- 如果不小心把密码提交了：请立刻**修改对应密码**，并清理 Git 历史。

---

## 7. 附录：华为云桌面 + ETX 手动后备路径（可选）

仅当你的 VPN **没有**直连 arch-13 的权限、必须走图形跳板时才需要：

1. 连上 VPN 后，浏览器打开**华为云桌面** `https://192.17.7.17`，用云桌面账号登录。
2. 在云桌面里打开 **ETX** `http://192.17.10.10:8080/etx/`，用 ETX 账号登录，再连到 arch-13。
3. 把上述账号填到 `config.json` 的 `gui_fallback_optional` 中备查（本工具的自动化命令仍以直连 SSH 为主）。

> 直连可用时，本附录可完全忽略，`gui_fallback_optional` 留空即可。

---

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `kt3.py` | 主程序（命令行工具） |
| `config.example.json` | 配置模板（可提交；复制为 `config.json` 后填写） |
| `config.json` | 你的个人配置（含密码，**已 gitignore，请勿提交**） |
| `requirements.txt` | Python 依赖（`paramiko`、`scp`） |
| `.gitignore` | 忽略 `config.json` 等敏感/产物文件 |
