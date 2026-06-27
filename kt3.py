#!/usr/bin/env python3
"""kt3.py —— 连接 arch-13 实验机、跑模拟器的跨平台命令行工具。

连接模型（重要）：
    本机(Windows/macOS/Linux)
      → 深信服 EasyConnect VPN（需手动输入用户名/密码 + 图形验证码，无法脚本化）
      → 直连 ssh/scp 到 arch-13 (192.10.100.37:22)
    VPN 打通了实验室内网，因此**不需要**华为云桌面 / ETX 这些图形跳板。

所有连接参数都来自脚本同目录下的 config.json：
    shared.arch13_host / shared.arch13_port  —— 公共项
    arch13.username / arch13.password        —— 每人不同
    arch13.work_dir                          —— 每人不同（你在 arch-13 上的工作目录）
密码只存在 config.json 里，本工具**绝不**打印密码。

用法：
    python kt3.py setup                      首次使用：交互式生成 config.json
    python kt3.py check                      检查 VPN/SSH 是否连通
    python kt3.py exec  "<命令>"             在 arch-13 直接执行命令（不自动 cd）
    python kt3.py run   "<命令>"             先 cd 到工作目录再执行（跑模拟器常用）
    python kt3.py upload <本地> [远端]       上传单个文件（远端默认= 工作目录/同名文件）
    python kt3.py download <远端> <本地>     下载单个文件
    python kt3.py sync  <本地目录> [子目录]  递归上传整个目录到工作目录(/子目录)

退出码：exec/run 透传远端命令退出码；其余命令成功为 0，出错为非 0。
"""
import json
import posixpath
import shlex
import socket
import sys
from pathlib import Path

# getpass 用于读取密码时不回显
import getpass

# ---- 路径与常量 ----------------------------------------------------------
SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_FILE = SCRIPT_DIR / "config.json"          # 个人配置（含密码，已 gitignore）
EXAMPLE_FILE = SCRIPT_DIR / "config.example.json"  # 模板（不含真实密码，可提交）

CONNECT_TIMEOUT = 10   # SSH 连接超时（秒）
TCP_PROBE_TIMEOUT = 3  # check 命令的 TCP 探测超时（秒）

# 必填字段（section, key）：值不能为空、也不能仍含 "FILL_ME" 占位符。
REQUIRED_FIELDS = [
    ("vpn", "username"),
    ("vpn", "password"),
    ("arch13", "username"),
    ("arch13", "password"),
    ("arch13", "work_dir"),
]

# 当 config.example.json 缺失时，setup 用这个内置模板兜底（公共项与示例保持一致）。
DEFAULT_TEMPLATE = {
    "_comment": (
        "复制本文件为 config.json 后填写。带 FILL_ME 的是每人不同、必须填写的项；"
        "shared 是公共项，一般不用改。config.json 含密码，已被 .gitignore，请勿提交。"
    ),
    "shared": {
        "vpn_server": "https://ns.smart-core.cn:440",
        "arch13_host": "192.10.100.37",
        "arch13_port": 22,
        "cloud_desktop_url": "https://192.17.7.17",
        "etx_url": "http://192.17.10.10:8080/etx/",
    },
    "vpn": {"username": "FILL_ME_你的VPN账号", "password": "FILL_ME_你的VPN密码"},
    "arch13": {
        "username": "FILL_ME_你的arch13账号(通常与ETX/云桌面账号相同)",
        "password": "FILL_ME_你的arch13密码",
        "work_dir": "FILL_ME_你在arch13上的工作目录, 例如 /project/home/<账号>/.../risc_nn_riscv",
    },
    "gui_fallback_optional": {
        "_comment": (
            "仅当你的VPN没有直连arch13权限、必须走华为云桌面+ETX时才需要；直连可用时留空即可。"
        ),
        "cloud_desktop_username": "",
        "cloud_desktop_password": "",
        "etx_username": "",
        "etx_password": "",
    },
}


# ---- 依赖懒加载（给出友好的缺依赖提示）-----------------------------------
def _import_paramiko():
    try:
        import paramiko  # noqa: WPS433 (运行时再导入，便于给出友好提示)
        return paramiko
    except ImportError:
        print("缺少依赖 paramiko。请先运行:  pip install -r requirements.txt")
        sys.exit(1)


def _import_scp():
    try:
        from scp import SCPClient
        return SCPClient
    except ImportError:
        print("缺少依赖 scp。请先运行:  pip install -r requirements.txt")
        sys.exit(1)


# ---- 配置读取与校验 ------------------------------------------------------
def _clean(value) -> str:
    """把字段值规整成字符串；空值或仍含 FILL_ME 占位符的一律视为“未填写”。"""
    if not isinstance(value, str):
        return ""
    if "FILL_ME" in value:
        return ""
    return value.strip()


def find_missing_fields(cfg: dict) -> list:
    """返回所有“未填写”的必填字段（形如 'arch13.work_dir'）。"""
    missing = []
    for section, key in REQUIRED_FIELDS:
        value = (cfg.get(section) or {}).get(key, "")
        if not _clean(value):
            missing.append(f"{section}.{key}")
    return missing


def require_config() -> dict:
    """加载并校验 config.json；缺失或未填全则打印中文指引并以非 0 退出。"""
    if not CONFIG_FILE.exists():
        print("未找到 config.json。")
        print("请先运行:  python kt3.py setup")
        print("按提示填写你的 VPN / arch-13 账号信息，生成 config.json 后再使用其他命令。")
        sys.exit(2)
    try:
        cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"config.json 解析失败: {exc}")
        print("请检查 JSON 格式，或直接重新运行:  python kt3.py setup")
        sys.exit(2)

    missing = find_missing_fields(cfg)
    if missing:
        print("config.json 还有未填写的必填项: " + ", ".join(missing))
        print("请运行:  python kt3.py setup  重新填写。")
        sys.exit(2)
    return cfg


# ---- SSH / SCP 底层 ------------------------------------------------------
def connect(cfg: dict):
    """建立到 arch-13 的“仅密码认证”SSH 连接。

    look_for_keys / allow_agent 都关闭，确保只用 config.json 里的密码，
    不会误用本机其它密钥或 ssh-agent 身份。host/port 取自 shared 公共项。
    """
    paramiko = _import_paramiko()
    shared = cfg["shared"]
    arch13 = cfg["arch13"]

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(
        hostname=shared["arch13_host"],
        port=int(shared.get("arch13_port", 22)),
        username=arch13["username"],
        password=arch13["password"],
        look_for_keys=False,
        allow_agent=False,
        timeout=CONNECT_TIMEOUT,
        banner_timeout=CONNECT_TIMEOUT,
        auth_timeout=CONNECT_TIMEOUT,
    )
    return client


def connect_or_exit(cfg: dict):
    """connect() 的封装：把常见失败翻译成中文指引（VPN 未连 / 账号密码错）。"""
    paramiko = _import_paramiko()
    try:
        return connect(cfg)
    except paramiko.AuthenticationException:
        print("arch-13 账号或密码有误，请用 python kt3.py setup 重新填写。")
        sys.exit(1)
    except (socket.timeout, OSError, paramiko.SSHException) as exc:
        host = cfg["shared"]["arch13_host"]
        vpn_user = _clean(cfg.get("vpn", {}).get("username")) or "你的VPN账号"
        print(
            f"无法连接 arch-13 ({host})。请先打开 EasyConnect 用你的VPN账号"
            f"({vpn_user})登录(验证码需手动输入)，连上VPN后重试。"
        )
        print(f"（底层错误: {type(exc).__name__}: {exc}）")
        sys.exit(1)


def run_exec(client, command: str, timeout: int = 120):
    """执行命令并一次性收集结果，返回 (exit_code, stdout, stderr)。"""
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    exit_code = stdout.channel.recv_exit_status()
    out = stdout.read().decode("utf-8", errors="replace")
    err = stderr.read().decode("utf-8", errors="replace")
    return exit_code, out, err


def run_exec_stream(client, command: str, timeout: int = 86400) -> int:
    """执行命令并**实时**逐行打印 stdout（适合长时间跑模拟器），返回退出码。"""
    _stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
    for line in iter(stdout.readline, ""):
        sys.stdout.write(line)
        sys.stdout.flush()
    exit_code = stdout.channel.recv_exit_status()
    err = stderr.read().decode("utf-8", errors="replace")
    if err:
        sys.stderr.write(err if err.endswith("\n") else err + "\n")
    return exit_code


def tcp_probe(host: str, port: int, timeout: int) -> bool:
    """快速判断 host:port 是否可达（用来判断 VPN 是否已连通）。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


# ---- 各子命令 ------------------------------------------------------------
def cmd_check(cfg: dict) -> int:
    paramiko = _import_paramiko()
    shared = cfg["shared"]
    host = shared["arch13_host"]
    port = int(shared.get("arch13_port", 22))

    # (1) 先做一次快速 TCP 探测：连不上多半是 VPN 没连。
    print(f"正在探测 arch-13 ({host}:{port}) ...")
    if not tcp_probe(host, port, TCP_PROBE_TIMEOUT):
        vpn_user = _clean(cfg.get("vpn", {}).get("username")) or "你的VPN账号"
        print(
            f"无法连接 arch-13。请先打开 EasyConnect 用你的VPN账号({vpn_user})"
            f"登录(验证码需手动输入)，连上VPN后重试。"
        )
        return 1

    # (2) TCP 通了，再用 SSH 登录并打印身份信息。
    print("TCP 可达，正在用 SSH 登录验证 ...")
    try:
        client = connect(cfg)
    except paramiko.AuthenticationException:
        print("arch-13 账号或密码有误，请用 python kt3.py setup 重新填写。")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"SSH 连接失败: {type(exc).__name__}: {exc}")
        return 1

    try:
        _code, out, err = run_exec(client, "hostname; whoami; pwd")
    finally:
        client.close()

    out = out.strip()
    print("\n--- arch-13 返回 ---")
    if out:
        print(out)
    if err.strip():
        print(err.strip())

    if "arch-13" in out:
        print("\n连接成功 ✓ 已登录 arch-13。")
    else:
        print("\n已登录，但主机名未包含 'arch-13'，请确认目标主机是否正确。")
    return 0


def cmd_exec(cfg: dict, command: str) -> int:
    """直接执行命令（不自动 cd 工作目录）。"""
    client = connect_or_exit(cfg)
    try:
        code, out, err = run_exec(client, command, timeout=600)
    finally:
        client.close()
    if out:
        sys.stdout.write(out if out.endswith("\n") else out + "\n")
    if err:
        sys.stderr.write(err if err.endswith("\n") else err + "\n")
    # 退出码打到 stderr，保持 stdout 干净，方便重定向命令输出。
    sys.stderr.write(f"[退出码] {code}\n")
    return code


def cmd_run(cfg: dict, command: str) -> int:
    """先 cd 到工作目录再执行命令，并实时打印输出（跑模拟器常用）。"""
    work_dir = cfg["arch13"]["work_dir"]
    full = f"cd {shlex.quote(work_dir)} && {command}"
    print(f"在 arch-13 执行: {full}\n")
    client = connect_or_exit(cfg)
    try:
        code = run_exec_stream(client, full, timeout=86400)
    finally:
        client.close()
    sys.stderr.write(f"\n[退出码] {code}\n")
    return code


def cmd_upload(cfg: dict, local_path: str, remote_path) -> int:
    """上传单个文件；远端默认= 工作目录 + 同名文件，并按需创建父目录。"""
    SCPClient = _import_scp()
    work_dir = cfg["arch13"]["work_dir"]

    local = Path(local_path)
    if not local.exists():
        print(f"本地文件不存在: {local}")
        return 1
    if not local.is_file():
        print(f"upload 只处理单个文件；如需上传目录请用:  python kt3.py sync {local}")
        return 1

    if not remote_path:
        remote_path = posixpath.join(work_dir, local.name)

    client = connect_or_exit(cfg)
    try:
        remote_parent = posixpath.dirname(remote_path)
        if remote_parent:
            run_exec(client, f"mkdir -p {shlex.quote(remote_parent)}")
        with SCPClient(client.get_transport()) as scp:
            scp.put(str(local), remote_path)
    finally:
        client.close()

    print(f"[OK] 已上传 {local.stat().st_size} 字节 -> {cfg['shared']['arch13_host']}:{remote_path}")
    return 0


def cmd_download(cfg: dict, remote_path: str, local_path: str) -> int:
    """下载单个文件到本地（自动创建本地父目录）。"""
    SCPClient = _import_scp()
    local = Path(local_path)
    local.parent.mkdir(parents=True, exist_ok=True)

    client = connect_or_exit(cfg)
    try:
        with SCPClient(client.get_transport()) as scp:
            scp.get(remote_path, str(local))
    finally:
        client.close()

    if local.exists():
        print(f"[OK] 已下载 {local.stat().st_size} 字节 <- {cfg['shared']['arch13_host']}:{remote_path}")
        return 0
    print(f"[FAIL] 下载后本地未找到文件: {local}")
    return 1


def cmd_sync(cfg: dict, local_dir: str, remote_subdir) -> int:
    """递归上传整个本地目录到 工作目录(/子目录)。这就是“上传我的 risc_nn_riscv”流程。"""
    SCPClient = _import_scp()
    work_dir = cfg["arch13"]["work_dir"]

    local = Path(local_dir).resolve()
    if not local.is_dir():
        print(f"本地目录不存在或不是目录: {local}")
        return 1

    # 目标父目录：work_dir，或 work_dir/remote_subdir。
    # 递归上传后，本地目录会作为 远端父目录/<本地目录名> 出现。
    remote_parent = work_dir if not remote_subdir else posixpath.join(work_dir, remote_subdir)
    remote_result = posixpath.join(remote_parent, local.name)

    print("准备递归上传目录:")
    print(f"  本地: {local}")
    print(f"  远端: {cfg['shared']['arch13_host']}:{remote_result}")
    print("注意: 目录较大时上传会比较慢，请耐心等待 ...")

    client = connect_or_exit(cfg)
    try:
        run_exec(client, f"mkdir -p {shlex.quote(remote_parent)}")
        with SCPClient(client.get_transport()) as scp:
            scp.put(str(local), remote_parent, recursive=True)
    finally:
        client.close()

    print(f"[OK] 目录已上传 -> {cfg['shared']['arch13_host']}:{remote_result}")
    return 0


# ---- setup（交互式生成 config.json）-------------------------------------
def _load_template() -> dict:
    """读取 config.example.json 作为结构与公共项的来源；缺失则用内置模板。"""
    if EXAMPLE_FILE.exists():
        try:
            return json.loads(EXAMPLE_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
    return json.loads(json.dumps(DEFAULT_TEMPLATE))  # 深拷贝兜底模板


def prompt_value(label: str, current: str = "", allow_blank: bool = False) -> str:
    """读取一个普通字段；直接回车保留方括号内的当前值。"""
    while True:
        hint = f" [{current}]" if current else ""
        value = input(f"{label}{hint}: ").strip()
        if not value:
            value = current
        if value or allow_blank:
            return value
        print("  此项必填，请输入。")


def prompt_secret(label: str, current: str = "", allow_blank: bool = False) -> str:
    """读取一个密码字段（不回显，也绝不显示已有密码原文）。"""
    while True:
        hint = "（已设置，回车保留）" if current else ""
        value = getpass.getpass(f"{label}{hint}: ").strip()
        if not value:
            value = current
        if value or allow_blank:
            return value
        print("  此项必填，请输入。")


def cmd_setup() -> int:
    cfg = _load_template()  # 结构 + 公共项默认值

    existing = None
    if CONFIG_FILE.exists():
        ans = input("检测到已存在 config.json，是否重新填写并覆盖？(y/N): ").strip().lower()
        if ans not in ("y", "yes"):
            print("已取消，未修改 config.json。")
            return 0
        try:
            existing = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            print("（注意：现有 config.json 解析失败，将忽略其内容重新填写。）")
            existing = None

    src = existing or {}

    def cur(section: str, key: str) -> str:
        return _clean((src.get(section) or {}).get(key, ""))

    print("\n=== 填写个性化信息（直接回车可保留方括号中的当前值）===\n")
    cfg["vpn"]["username"] = prompt_value("VPN 账号", cur("vpn", "username"))
    cfg["vpn"]["password"] = prompt_secret("VPN 密码", cur("vpn", "password"))
    cfg["arch13"]["username"] = prompt_value(
        "arch-13 账号（通常与 ETX/云桌面相同）", cur("arch13", "username")
    )
    cfg["arch13"]["password"] = prompt_secret("arch-13 密码", cur("arch13", "password"))
    cfg["arch13"]["work_dir"] = prompt_value(
        "arch-13 工作目录（如 /project/home/<账号>/.../risc_nn_riscv）",
        cur("arch13", "work_dir"),
    )

    print("\n--- 以下为可选的「华为云桌面 + ETX」后备账号；直连可用时可直接回车留空 ---")
    g = cfg["gui_fallback_optional"]
    g["cloud_desktop_username"] = prompt_value(
        "云桌面账号（可空）", cur("gui_fallback_optional", "cloud_desktop_username"), allow_blank=True
    )
    g["cloud_desktop_password"] = prompt_secret(
        "云桌面密码（可空）", cur("gui_fallback_optional", "cloud_desktop_password"), allow_blank=True
    )
    g["etx_username"] = prompt_value(
        "ETX 账号（可空）", cur("gui_fallback_optional", "etx_username"), allow_blank=True
    )
    g["etx_password"] = prompt_secret(
        "ETX 密码（可空）", cur("gui_fallback_optional", "etx_password"), allow_blank=True
    )

    missing = find_missing_fields(cfg)
    if missing:
        print("\n仍有必填项为空: " + ", ".join(missing) + "，请重新运行 setup。")
        return 1

    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\n已保存配置: {CONFIG_FILE}")
    print("该文件包含密码，已被 .gitignore 忽略，请勿提交到 Git 仓库。")
    print("下一步: 打开 EasyConnect 登录 VPN 后，运行  python kt3.py check  验证连接。")
    return 0


# ---- 入口 ----------------------------------------------------------------
def _usage(stream=sys.stdout) -> None:
    stream.write((__doc__ or "").strip() + "\n")


def main(argv) -> int:
    if len(argv) < 2:
        _usage(sys.stderr)
        return 2

    sub = argv[1]
    if sub in ("-h", "--help", "help"):
        _usage(sys.stdout)
        return 0

    if sub == "setup":
        return cmd_setup()

    if sub == "check":
        return cmd_check(require_config())

    if sub == "exec":
        if len(argv) < 3:
            print('用法: python kt3.py exec "<命令>"')
            return 2
        return cmd_exec(require_config(), argv[2])

    if sub == "run":
        if len(argv) < 3:
            print('用法: python kt3.py run "<命令>"')
            return 2
        return cmd_run(require_config(), argv[2])

    if sub == "upload":
        if len(argv) < 3:
            print("用法: python kt3.py upload <本地文件> [远端路径]")
            return 2
        remote = argv[3] if len(argv) >= 4 else None
        return cmd_upload(require_config(), argv[2], remote)

    if sub == "download":
        if len(argv) < 4:
            print("用法: python kt3.py download <远端文件> <本地路径>")
            return 2
        return cmd_download(require_config(), argv[2], argv[3])

    if sub == "sync":
        if len(argv) < 3:
            print("用法: python kt3.py sync <本地目录> [远端子目录]")
            return 2
        remote_subdir = argv[3] if len(argv) >= 4 else None
        return cmd_sync(require_config(), argv[2], remote_subdir)

    print(f"未知命令: {sub}\n")
    _usage(sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except KeyboardInterrupt:
        print("\n已取消。")
        sys.exit(130)
    except Exception as exc:  # noqa: BLE001 - 统一输出一行干净的错误
        sys.stderr.write(f"[ERROR] {type(exc).__name__}: {exc}\n")
        sys.exit(1)
