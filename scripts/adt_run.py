#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SAP ADT 写-激活-运行 工具（基于 abap-adt-api 正确协议）

⚠️ 优先级提醒：日常 90% 的活（读/写/激活/跑报表/Unit/ATC/跨表查数）优先用 sapcli，
   别一上来就用本脚本——ADT 裸连容易 CSRF 过期/403/锁冲突卡住。sapcli 帮你封装好了这些。
   本脚本只在 sapcli 搞不定时兜底：ExecuteABAP 拿结构化值（abap 命令）、控锁/CSRF/激活 XML 细节。

用法:
  python adt_run.py exec  "<ABAP代码>"          # 建临时程序→写码→激活→跑→删
  python adt_run.py abap  "<ABAP代码>"          # ExecuteABAP：单元测试注入跑代码，返回结构化值
  python adt_run.py create ZPROGNAME           # 建程序
  python adt_run.py write ZPROGNAME "<源码>"    # 加锁写源码
  python adt_run.py activate ZPROGNAME
  python adt_run.py run ZPROGNAME
  python adt_run.py delete ZPROGNAME

ExecuteABAP（abap 命令）payload 写法（关键，踩坑最多）：
  - 代码里给变量 result 赋值，跑完把这个值带回来。例：
      result = |物料={ lv_matnr } 用量={ lv_menge }|.
  - 要返回多个值，拼进 result，用 ` 做分隔符（SAP 把值内换行转成 #，别用换行分隔）：
      data lv1 type string. lv1 = |物料={ lv_matnr }|.
      data lv2 type string. lv2 = |日期={ sy-datum }|.
      result = lv1 && | ` | && lv2.
  - payload 是完整 ABAP 语句，可声明变量、调函数、查表；末尾带句点。
  - 字符串模板 |{ var }| 里的花括号没问题（脚本用占位符注入，不是 str.format）。
  - 别用多次 cl_aunit_assert=>fail() 返回多值——fail 会立刻中断测试方法，只有第一个生效。
"""
import sys, io, os, uuid, re, requests, urllib3
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sap_config import load as _load_cfg, guard_write as _guard_write
urllib3.disable_warnings()

CFG = _load_cfg()   # 凭证从环境变量或 ~/.sapdev/config.json 读，代码里不存密码
BASE = f"{CFG['scheme']}://{CFG['ashost']}:{CFG['port']}"
ADT = "/sap/bc/adt"
CT_PROG = "application/vnd.sap.adt.programs.programs.v2+xml"
LOCK_ACCEPT = "application/*,application/vnd.sap.as+xml;charset=UTF-8;dataname=com.sap.adt.lock.result"

# ============ ExecuteABAP：单元测试注入跑代码 ============
# 原理：建临时全局测试类 → 把用户代码包进 FOR TESTING 方法 → 用 assert_equals
# 故意让断言失败（act≠exp），值通过 msg 塞进断言消息 → 跑 AUnit（旧系统要 --compat）
# → 从断言 alert 里解出值 → 删临时类。全程 $TMP、无传输请求、跑完删。
# 类的生命周期和 AUnit 跑全走 sapcli 子进程（手写 ADT class 端点在部分系统 404）。
ABAP_TEMPLATE = '''class __CLS__ definition public final for testing risk level harmless duration short.
  public section.
    methods run_code for testing raising cx_static_check.
endclass.
class __CLS__ implementation.
  method run_code.
    data abap_false type abap_bool.
    data result type string.
    " ===== injected payload start =====
__PAYLOAD__
    " ===== injected payload end =====
    " 故意让断言失败（act≠exp），值才通过 msg 进 alert 带回
    cl_aunit_assert=>assert_equals( act = abap_false exp = abap_true msg = |{ result }| ).
  endmethod.
endclass.'''

# 注意：payload 里常含 ABAP 字符串模板 { sy-datum } 这种花括号，
# 所以不能用 str.format() 注入（会把 {} 当格式字段），改用占位符替换。

# 值怎么带回：payload 里给 result 赋值（可多次 cl_aunit_assert=>fail( msg = |{ x }| ) 返回多个值）


def _sapcli():
    """定位 sapcli.exe"""
    env = os.environ.get("SAPCLI_PATH")
    if env and os.path.exists(env):
        return env
    import glob as _g
    for pat in (os.path.expandvars(r"%APPDATA%\Python\Python*\Scripts\sapcli.exe"),
                os.path.expanduser("~/.local/bin/sapcli")):
        hits = _g.glob(pat)
        if hits:
            return hits[-1]
    raise SystemExit("❌ 找不到 sapcli.exe，设 SAPCLI_PATH")


def _sapcli_run(args, stdin=None):
    """跑 sapcli 子命令，返回 (stdout文本, stderr文本, code)"""
    import subprocess
    base = [_sapcli(), "--ashost", CFG["ashost"], "--sysnr", CFG["sysnr"],
            "--client", CFG["client"], "--port", CFG["port"],
            "--user", CFG["user"], "--password", CFG["password"]]
    if CFG.get("ssl", "no").lower() in ("no", "false", "0"):
        base.append("--no-ssl")
    p = subprocess.run(base + args, input=stdin, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE)
    out = p.stdout.decode("utf-8", "replace")
    # sapcli 输出常是 UTF-8 字节被当 latin-1，修回来
    try:
        out = out.encode("latin-1").decode("utf-8")
    except Exception:
        pass
    return out, p.stderr.decode("utf-8", "replace"), p.returncode


def _extract_values(aunit_xml):
    """从 AUnit 结果解出断言带回的值。
    我们的值在 failedAssertion alert 的 <title>Critical Assertion Error: '...'</title> 里。
    返回值列表。"""
    values = []
    # 匹配 <title>Critical Assertion Error: '值'</title>
    for m in re.finditer(r"Critical Assertion Error:\s*'((?:[^']|'')*)'", aunit_xml):
        v = m.group(1).replace("''", "'")  # SAP 把值里的单引号转义成 ''
        values.append(v)
    return values


def execute_abap(s, payload):
    """注入跑 ABAP：返回 (结果列表, 原始输出, 日志, 临时类名)。
    值从断言 msg 里解出来；payload 里给 result 赋值即返回该值。"""
    name = "ZTEMP_UTEST_" + uuid.uuid4().hex[:8].upper()
    src = ABAP_TEMPLATE.replace("__CLS__", name).replace("__PAYLOAD__", payload)
    log = []
    tmpf = os.path.join(os.getcwd(), f"{name.lower()}.clas.abap")
    io.open(tmpf, "w", encoding="utf-8").write(src)

    out, err, code = _sapcli_run(["class", "create", name, "ExecuteABAP", "$TMP"])
    log.append(f"建类:{code}")
    if code != 0:
        return None, out + err, log + [f"建类失败:{err[:200]}"], name

    out, err, code = _sapcli_run(["class", "write", "--type", "main", name, tmpf])
    log.append(f"写码:{code}")

    out, err, code = _sapcli_run(["class", "activate", name])
    log.append(f"激活:{code}")

    # 旧系统只认 --compat 旧版 AUnit 协议，新系统不带也行，这里统一带
    out, err, code = _sapcli_run(["aunit", "run", "class", name, "--compat", "--output", "raw"])
    log.append(f"AUnit:{code}")
    values = _extract_values(out)

    _sapcli_run(["class", "delete", name]); log.append("已删临时类")
    try:
        os.remove(tmpf)
    except Exception:
        pass
    return values, out, log, name


# ============ 外部断点管理（纯 HTTP 能做的那档调试能力）============
# 完整交互式调试（断点→单步→看变量）走纯 HTTP 有死结：调试监听器阻塞（默认 240s），
# 且分散在多个 HTTP 调用里会丢 debuggee（vibing 也绕不开，最终靠 RFC 长连接）。
# 所以此处只做"外部断点"：设好断点→你在 SAP GUI/ADT 里跑程序命中→交互调试。
# AI 的价值是帮你定位该在哪几行设断点、批量设/清断点。

BP_CT = "application/vnd.sap.adt.debugger.breakpoints.v1+xml"
BP_NS = "http://www.sap.com/adt/debugger"
# ADT 断点按 ideId 存（IDE 状态）。必须用固定 ideId，设/查/清才操作同一套，
# 否则每次随机 ideId 会各自为政，查不到也清不掉之前设的。
BP_IDE_ID = "SAPGONGFANG_CONST"      # 固定 IDE 标识
BP_TERM_ID = "%_USER"                # user 模式下 terminalId 固定 %_USER


BP_REC = os.path.join(os.path.expanduser("~"), ".sapdev", "breakpoints.json")


def _rec_load():
    """读本地断点记录（ADT 的 GET 查不到断点，靠本地记）"""
    try:
        import json
        return json.load(io.open(BP_REC, "r", encoding="utf-8"))
    except Exception:
        return []


def _rec_save(items):
    """存本地断点记录"""
    import json
    os.makedirs(os.path.dirname(BP_REC), exist_ok=True)
    json.dump(items, io.open(BP_REC, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def _rec_add(objname, line, condition):
    items = _rec_load()
    items.append({"object": objname.upper(), "line": line, "condition": condition or ""})
    _rec_save(items)


def bp_list(s):
    """列已设的外部断点（从本地记录读——ADT 的 GET 永远返回空，断点是 IDE 状态）"""
    items = _rec_load()
    if not items:
        return 200, "无断点"
    lines = []
    for it in items:
        cond = f"  条件={it['condition']}" if it.get("condition") else ""
        lines.append(f"  {it['object']}  行={it['line']}{cond}")
    return 200, f"共 {len(items)} 个断点:\n" + "\n".join(lines)


def bp_set(s, objtype, objname, line, condition=None):
    """设外部行断点。objtype: program|class, objname: 对象名, line: 行号
    格式照 ADAM/vibing 实测：根元素带 scope/debuggingMode/requestUser/ideId 属性，
    用 partial sync 增量加（不覆盖已设的），breakpoint 用 kind="line"、uri 用 #start=行号。
    返回 (status, 文本)"""
    if objtype == "class":
        src_uri = f"/sap/bc/adt/oo/classes/{objname.upper()}/source/main"
    else:
        src_uri = f"/sap/bc/adt/programs/programs/{objname.upper()}/source/main"
    user = CFG["user"].upper()
    client_id = uuid.uuid4().hex[:8]
    cond_attr = f' condition="{condition}"' if condition else ""
    body = (f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<dbg:breakpoints xmlns:dbg="{BP_NS}" xmlns:adtcore="http://www.sap.com/adt/core"'
            f' scope="external" debuggingMode="user" requestUser="{user}"'
            f' terminalId="{BP_TERM_ID}" ideId="{BP_IDE_ID}" systemDebugging="false" deactivated="false">'
            f'<syncScope mode="partial"><adtcore:objectReference adtcore:uri="{src_uri}"/></syncScope>'
            f'<breakpoint kind="line" clientId="{client_id}" skipCount="0"'
            f' adtcore:uri="{src_uri}#start={line}"{cond_attr}/>'
            f'</dbg:breakpoints>')
    r = s.req("POST", ADT + "/debugger/breakpoints", data=body.encode(),
              headers={"Accept": "application/xml", "Content-Type": "application/xml"})
    if r.status_code in (200, 201):
        # SAP 会对每条断点回 id 或 errorMessage（无效行会被拒）
        if "errorMessage" in r.text:
            em = re.search(r"<(?:\w+:)?errorMessage>([^<]+)<", r.text)
            return r.status_code, f"⚠ SAP 拒绝此行: {em.group(1) if em else '未知原因'}（该行可能没有可执行语句）"
        _rec_add(objname, line, condition)
        return r.status_code, f"✅ 断点已设: {objname.upper()} 行 {line}（在 SAP GUI/ADT 里跑程序会命中）"
    return r.status_code, f"设断点失败 [{r.status_code}]: {r.text[:300]}"


def bp_clear(s):
    """清空外部断点。发一个空的 full-sync 集合即清空本 ideId 的全部断点（照 ADAM 实测），
    同时清本地记录。返回 (清掉数, 明细)"""
    n = len(_rec_load())
    user = CFG["user"].upper()
    body = (f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<dbg:breakpoints xmlns:dbg="{BP_NS}" xmlns:adtcore="http://www.sap.com/adt/core"'
            f' scope="external" debuggingMode="user" requestUser="{user}"'
            f' terminalId="{BP_TERM_ID}" ideId="{BP_IDE_ID}" systemDebugging="false" deactivated="false">'
            f'<syncScope mode="full"></syncScope>'
            f'</dbg:breakpoints>')
    r = s.req("POST", ADT + "/debugger/breakpoints", data=body.encode(),
              headers={"Accept": "application/xml", "Content-Type": "application/xml"})
    # 不管服务端结果，本地记录清掉；顺带删 listener 兜底（会连带删用户外部断点）
    _rec_save([])
    s.req("DELETE", ADT + "/debugger/listeners",
          params={"debuggingMode": "user", "requestUser": user})
    if r.status_code in (200, 201, 204):
        return n, "✅ 已清空全部断点"
    return n, f"清空请求 [{r.status_code}]，本地记录已清"

class S:
    def __init__(self):
        self.s = requests.Session()
        self.csrf = None
    def h(self, extra=None):
        h = {"Authorization": "Basic " + __import__("base64").b64encode(f"{CFG['user']}:{CFG['password']}".encode()).decode(),
             "X-SAP-Client": CFG["client"], "sap-language": CFG["lang"],
             "X-sap-adt-sessiontype": "stateful",
             "sap-adt-connection-id": str(uuid.uuid4())}
        if extra: h.update(extra)
        return h
    def req(self, method, path, **kw):
        # 确保 stateful 会话 + csrf
        h = self.h(kw.pop("headers", None))
        if self.csrf: h["x-csrf-token"] = self.csrf
        params = {"sap-client": CFG["client"]}
        params.update(kw.pop("params", None) or {})
        r = self.s.request(method, BASE + path, headers=h, params=params,
                           timeout=60, verify=False, **kw)
        if r.status_code == 403 and "CSRF" in r.text:
            self.fetch_csrf(); h["x-csrf-token"] = self.csrf
            r = self.s.request(method, BASE + path, headers=h, params=params,
                               timeout=60, verify=False, **kw)
        return r
    def fetch_csrf(self):
        h = self.h({"X-CSRF-Token": "Fetch", "Accept": "application/xml"})
        r = self.s.get(BASE + ADT + "/programs/programs", headers=h,
                       params={"sap-client": CFG["client"]}, timeout=30, verify=False)
        self.csrf = r.headers.get("X-CSRF-Token")

def create(s, name, desc="临时程序"):
    body = (f'<?xml version="1.0" encoding="utf-8"?><abapProgram xmlns="http://www.sap.com/adt/programs/programs" '
            f'xmlns:adtcore="http://www.sap.com/adt/core" adtcore:name="{name}" adtcore:type="PROG/PM" '
            f'adtcore:description="{desc}"><adtcore:packageRef adtcore:name="$TMP"/></abapProgram>')
    r = s.req("POST", ADT + "/programs/programs", data=body.encode(),
              headers={"Accept": CT_PROG, "Content-Type": CT_PROG})
    return r.status_code, r.text[:200]

def lock(s, name):
    url = ADT + f"/programs/programs/{name}"
    r = s.req("POST", url, headers={"Accept": LOCK_ACCEPT},
              params={"sap-client": CFG["client"], "_action": "LOCK", "accessMode": "MODIFY"})
    m = re.search(r"<LOCK_HANDLE>([^<]+)</LOCK_HANDLE>", r.text)
    return (m.group(1) if m else None), r.status_code, r.text[:200]

def write(s, name, src, lh):
    url = ADT + f"/programs/programs/{name}/source/main"
    r = s.req("PUT", url, data=src.encode("utf-8"),
              headers={"Content-Type": "text/plain; charset=utf-8", "Accept": "text/plain"},
              params={"sap-client": CFG["client"], "lockHandle": lh})
    return r.status_code, r.text[:200]

def unlock(s, name, lh):
    url = ADT + f"/programs/programs/{name}"
    s.req("POST", url, params={"sap-client": CFG["client"], "_action": "UNLOCK",
                               "lockHandle": __import__("urllib.parse", fromlist=["quote"]).quote(lh)})

def activate(s, name):
    url = ADT + f"/programs/programs/{name}"
    body = (f'<?xml version="1.0" encoding="utf-8"?><adtcore:objectReferences xmlns:adtcore="http://www.sap.com/adt/core">'
            f'<adtcore:objectReference adtcore:uri="{url}" adtcore:name="{name}"/></adtcore:objectReferences>')
    r = s.req("POST", ADT + "/activation", data=body.encode(),
              headers={"Content-Type": "application/xml", "Accept": "application/xml"},
              params={"sap-client": CFG["client"], "method": "activate"})
    return r.status_code, r.text

def run(s, name):
    url = ADT + f"/programs/programrun/{name}"
    r = s.req("POST", url, headers={"Accept": "text/plain"}, params={"sap-client": CFG["client"]})
    try:
        txt = r.content.decode("utf-8", errors="replace")
    except Exception:
        txt = r.text
    return r.status_code, txt

def delete(s, name):
    url = ADT + f"/programs/programs/{name}"
    lh, st, _ = lock(s, name)
    r = s.req("DELETE", url, headers={"Accept": CT_PROG},
              params={"sap-client": CFG["client"], "lockHandle": lh or ""})
    return r.status_code, r.text[:200]

def main():
    s = S(); s.fetch_csrf()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "exec"
    # 生产写保护：写命令先过闸门，读命令（run/bp-list）放行
    _WRITE_CMDS = {"exec", "abap", "create", "write", "activate", "delete", "bp-set", "bp-clear"}
    if cmd in _WRITE_CMDS:
        _guard_write(CFG, allow_prd="--allow-prd" in sys.argv)
    out = io.open(sys.argv[2] if cmd=="exec" else "x", "w", encoding="utf-8") if False else None
    if cmd == "exec":
        code = sys.argv[2]
        name = "ZTEMP_EXEC_" + uuid.uuid4().hex[:8].upper()
        print("建程序:", name, create(s, name))
        lh, st, body = lock(s, name); print("加锁:", st, "handle:", lh)
        print("写码:", write(s, name, code, lh))
        unlock(s, name, lh)
        print("激活:", activate(s, name))
        st, outp = run(s, name); print("运行 HTTP", st)
        outpath = os.path.join(os.getcwd(), "_exec_out.txt")
        io.open(outpath, "w", encoding="utf-8").write(outp)
        print("输出已存", outpath, "长度", len(outp))
        print("清理:", delete(s, name))
    elif cmd == "create":
        print(create(s, sys.argv[2]))
    elif cmd == "write":
        name, src = sys.argv[2], sys.argv[3]
        lh, st, b = lock(s, name); print("lock", st, lh)
        print("write", write(s, name, src, lh)); unlock(s, name, lh)
    elif cmd == "activate":
        print(activate(s, sys.argv[2]))
    elif cmd == "run":
        st, o = run(s, sys.argv[2]); print("HTTP", st); print(o[:2000])
    elif cmd == "delete":
        print(delete(s, sys.argv[2]))
    elif cmd == "abap":
        # ExecuteABAP：单元测试注入跑代码，返回结构化值
        # 用法: python adt_run.py abap "<ABAP代码>"
        # 代码里用 result 变量承载返回值（DATA result TYPE string），
        # 可多次 callRETURN(x) 或给 result 赋值；值从断言消息解出
        payload = sys.argv[2]
        values, aunit_xml, log, clsname = execute_abap(s, payload)
        print("执行日志:", " ".join(log))
        if values is None:
            print("❌ 执行失败")
            print(aunit_xml[:800])
        else:
            print(f"✅ 返回 {len(values)} 个值:")
            for i, v in enumerate(values, 1):
                print(f"  [{i}] {v}")
            outpath = os.path.join(os.getcwd(), "_abap_result.txt")
            io.open(outpath, "w", encoding="utf-8").write("\n".join(values))
            print("结果已存", outpath)
    elif cmd == "bp-list":
        st, msg = bp_list(s); print(f"[{st}] {msg}")
    elif cmd == "bp-set":
        # 用法: python adt_run.py bp-set program|class 对象名 行号 [条件]
        objtype, objname, line = sys.argv[2], sys.argv[3], sys.argv[4]
        cond = sys.argv[5] if len(sys.argv) > 5 else None
        st, msg = bp_set(s, objtype, objname, line, cond); print(msg)
    elif cmd == "bp-clear":
        ok, msg = bp_clear(s); print(f"清空 {ok} 个断点: {msg}")

if __name__ == "__main__":
    main()