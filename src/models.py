"""模型注册表 + LLM 工厂 + 视觉能力判断。

- MODEL_LIST：可选模型清单（显示名 / 类型 / 模型ID / 是否支持思考）
- get_vision_model_index()：返回"用户在设置里选的图片识别模型"的 index（没选返回 -1）
- _create_llm()：按 model_index 创建对应 LangChain ChatXxx 实例
- describe_images_with_vision()：用视觉模型把图片转文本，给非视觉模型使用
- check_ollama()：检测 Ollama 本机服务是否在线
"""
import os
import re
import urllib.request

from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from langchain_anthropic import ChatAnthropic
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_core.messages import HumanMessage

from . import state
from . import reasoning as _reasoning
from . import config


# 可选模型列表: (显示名, 类型, 模型ID, 支持思考)
# 用户自定义模型（来自 config.json: custom_models）会在加载时追加进来，类型 = "custom"
# 显示名直接用 model_id 本身（Claude Code 例外，固定 "Claude Code"）


def _build_builtin_model_list():
    """从 config 的各 provider model 数组生成 (显示名, type, model_id, supports_thinking)。
    显示名直接用 model_id 本身（Claude Code 例外）。"""
    out = []
    # Claude Code（CLI 模式）——固定一条，底层模型走 claude_code_model（空=CLI 默认）
    out.append(("Claude Code", "claude-code", "claude", False))
    for mid in config.MIMO_MODELS:
        out.append((mid, "mimo", mid, False))
    for mid in config.OLLAMA_MODELS:
        out.append((mid, "ollama", mid, True))   # 本地模型默认允许 thinking
    for mid in config.QWEN_CLOUD_MODELS:
        out.append((mid, "cloud", mid, False))
    for mid in config.ANTHROPIC_MODELS:
        out.append((mid, "anthropic", mid, False))
    for mid in config.GEMINI_MODELS:
        out.append((mid, "gemini", mid, False))
    for mid in config.DEEPSEEK_MODELS:
        out.append((mid, "deepseek", mid, False))
    # Responses API 模型（OpenAI Responses 协议：DeepSeek V4 等）
    # 与 deepseek（Chat Completions）是同族姐妹通道——走 output_version="responses/v1"
    # 的语义化格式（reasoning item / 内置 web_search / call_id 配对）。默认支持思考
    # （DeepSeek Responses 默认开启思考模式，reasoning 参数控制强度）。
    for mid in config.RESPONSES_MODELS:
        out.append((mid, "responses", mid, True))
    return out


BUILTIN_MODEL_LIST = _build_builtin_model_list()


def _build_model_list():
    """合成最终的 MODEL_LIST：内置 + 用户自定义。

    自定义条目 4-tuple 跟内置一致 (name, type, model_id, supports_thinking)，
    type 固定 = "custom"。真正的 protocol / base_url / api_key 走 config.CUSTOM_MODELS
    那个 dict（_create_llm 时按 model_id 反查）。
    """
    base = list(BUILTIN_MODEL_LIST)
    for cm in config.CUSTOM_MODELS or []:
        try:
            base.append((
                f"⚙ {cm.get('name', cm.get('model_id', '?'))}",
                "custom",
                cm.get("model_id", ""),
                bool(cm.get("supports_thinking", False)),
            ))
        except Exception:
            continue
    seen = {}
    for i, (name, mtype, mid, think) in enumerate(base):             # 同名的后几个说明白是哪条路：菜单里分得清，设置里按名字存也不会选到前一个
        seen[name] = seen.get(name, 0) + 1
        if seen[name] > 1:
            label = "Responses" if mtype == "responses" else str(mid or mtype)          # 不写第几个：删掉前面一个，编号就悄悄指到别的模型上了
            shown = f"{name}（{label}）"
            base[i] = (shown if shown not in seen else f"{shown}（{seen[name]}）", mtype, mid, think)
            seen[shown] = seen.get(shown, 0) + 1
    return base


MODEL_LIST = _build_model_list()


def refresh_model_list() -> dict[int, int]:
    """按（热更新后的）config 重建模型列表，返回 旧下标 → 新下标；旧的那项已经删掉的映射到 -1。

    **就地**改 BUILTIN_MODEL_LIST / MODEL_LIST：`from .models import MODEL_LIST` 抄走的是同一个
    list 对象，换成新对象的话那些地方还指着旧表。同一项的认法同 last_model_index：类型 + model_id
    相同，显示名也相同的优先（自定义模型可能和内置模型同 model_id）。
    建好的客户端（_LLM_CACHE）一并清掉：密钥 / Base URL 在建的时候就定了，不在缓存键里。"""
    old = list(MODEL_LIST)
    BUILTIN_MODEL_LIST[:] = _build_builtin_model_list()
    MODEL_LIST[:] = _build_model_list()
    _LLM_CACHE.clear()
    mapping = {}
    taken = set()
    for i, (name, mtype, mid, _) in enumerate(old):
        same = [j for j, (_, t, m, _) in enumerate(MODEL_LIST) if (t, m) == (mtype, mid)]
        exact = [j for j in same if MODEL_LIST[j][0] == name and j not in taken]
        pick = (exact or [j for j in same if j not in taken] or [-1])[0]
        if pick >= 0:
            taken.add(pick)
        mapping[i] = pick
    return mapping


# ── 模型标识解析（default_model_id / vision_model_id 共用）──
# 配置里写的既可以是 model_id，也可以是显示名。自定义模型的 model_id 可能和内置的撞车
# （如内置 deepseek-flash 与自定义「⚙ deepseek-v4.1-flash」同为 deepseek-flash），
# 只按 model_id 匹配永远命中列表里靠前的那个，所以显示名优先。

_GEAR_PREFIX = "⚙"


def _strip_gear(value) -> str:
    """去掉自定义模型显示名的 ⚙ 前缀（允许用户带或不带前缀地填）。"""
    v = str(value or "").strip()
    if v.startswith(_GEAR_PREFIX):
        v = v[len(_GEAR_PREFIX):].strip()
    return v


def _model_ref_rank(name, model_id, ref) -> int | None:
    """ref 在某一项上的匹配优先级：0 显示名完全一致 > 1 去掉 ⚙ 的显示名 > 2 带 ⚙ 填写的
    显示名 > 3 model_id。不匹配返回 None。"""
    if not ref:
        return None
    if name == ref:
        return 0
    plain_ref = _strip_gear(ref)
    if not plain_ref:
        return None
    plain_name = _strip_gear(name)
    if plain_name == ref:
        return 1
    if plain_name == plain_ref:
        return 2
    if str(model_id or "").strip() == plain_ref:
        return 3
    return None


def resolve_model_ref(ref, model_list=None, exclude_types=()):
    """把配置里的模型标识解析成 MODEL_LIST 下标；空值 / 找不到返回 -1。

    解析顺序：显示名完全一致 → 去掉 ⚙ 的显示名 → model_id。同一优先级取列表里靠前的。
    exclude_types 用来排掉不能承担该角色的类型（如图片识别模型不能是 claude-code）。
    """
    target = str(ref or "").strip()
    if not target:
        return -1
    entries = MODEL_LIST if model_list is None else model_list
    best, best_rank = -1, None
    for i, (name, mtype, model_id, _) in enumerate(entries):
        if mtype in exclude_types:
            continue
        rank = _model_ref_rank(name, model_id, target)
        if rank is not None and (best_rank is None or rank < best_rank):
            best, best_rank = i, rank
            if rank == 0:      # 已有最优匹配，同 rank 只需保留靠前的
                break
    if best < 0 and (m := re.fullmatch(r"(.+?)（(.+)）", target)):          # 存的时候有同名的、带着后缀；那个删掉以后它就叫回原名了
        best = next((i for i, (name, mtype, model_id, _) in enumerate(entries) if mtype not in exclude_types and _strip_gear(name) == _strip_gear(m[1])
                     and m[2].casefold() in (str(model_id).casefold(), str(mtype).casefold())), -1)
    return best


# ── 上次实际调用的模型（下次打开默认选它）──
# 记 类型 + model_id + 名字，不记序号：config 里的模型列表一改，序号就对不上了。
# 单独一个文件，不并进 ui_prefs.json：这里由 worker 线程写，和界面线程写偏好不抢同一个文件。

def _last_model_path():
    from .paths import memory_dir
    return os.path.join(memory_dir(), "last_model.json")


def remember_last_model(index):
    """记下这一轮实际用的模型。写失败不影响运行，只是下次打开还按默认模型。"""
    import json
    try:
        name, mtype, model_id, _ = MODEL_LIST[index]
        path = _last_model_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"name": name, "type": mtype, "model_id": model_id}, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def last_model_index():
    """上次实际调用的模型在当前列表里的序号；没记过、读不了、或已经从列表里删掉时返回 None。
    名字改了但类型和 model_id 没变的，仍算同一个模型。"""
    import json
    try:
        with open(_last_model_path(), encoding="utf-8") as f:
            last = json.load(f)
    except Exception:
        return None
    if not isinstance(last, dict):
        return None
    key = (last.get("type"), last.get("model_id"))
    same_key = [i for i, (_, mtype, mid, _) in enumerate(MODEL_LIST) if (mtype, mid) == key]
    exact = [i for i in same_key if MODEL_LIST[i][0] == last.get("name")]
    found = exact or same_key
    return found[0] if found else None


def _lookup_custom_model(model_id: str):
    """按 model_id 在 config.CUSTOM_MODELS 里找回完整配置。找不到返回 None。"""
    for cm in config.CUSTOM_MODELS or []:
        if cm.get("model_id") == model_id:
            return cm
    return None


def _looks_like_placeholder(value: str) -> bool:
    v = str(value or "").strip().lower()
    if not v:
        return True
    return "xxxx" in v or v in {"your-api-key", "your_api_key", "api-key", "sk-"}


def get_model_config_issues(model_index=None):
    """Return user-facing config problems for the selected model."""
    if model_index is None:
        model_index = state.current_model_index
    if model_index < 0 or model_index >= len(MODEL_LIST):
        return ["当前模型索引无效。"]

    name, mtype, model_id, _ = MODEL_LIST[model_index]
    issues = []

    def require_key(label, key):
        if _looks_like_placeholder(key):
            issues.append(f"{name} 需要先在设置里填 {label}。")

    if mtype == "cloud":
        require_key("qwen_api_key", config.CLOUD_API_KEY)
    elif mtype == "anthropic":
        require_key("anthropic_api_key", config.ANTHROPIC_API_KEY)
    elif mtype == "mimo":
        require_key("mimo_api_key", config.MIMO_API_KEY)
    elif mtype == "gemini":
        require_key("google_api_key", config.GOOGLE_API_KEY)
    elif mtype == "deepseek":
        require_key("deepseek_api_key", config.DEEPSEEK_API_KEY)
    elif mtype == "responses":
        require_key("responses_api_key", config.RESPONSES_API_KEY)
    elif mtype == "custom":
        cm = _lookup_custom_model(model_id) or {}
        if _looks_like_placeholder(cm.get("api_key", "")):
            issues.append(f"{name} 需要先在设置 → 自定义模型里填 api_key。")
        protocol = (cm.get("protocol") or "openai").lower()
        if protocol not in {"openai", "anthropic", "responses"}:
            issues.append(f"{name} 的 custom protocol 暂不支持：{protocol}")

    return issues


# 这些模型类型靠 API key 直接可用（新用户只要填 key 就能聊）。
# 排除 ollama（要本机起服务+拉模型）、claude-code（要本机装 claude CLI）——
# 新用户多半没搭这些，不该算作"已有可用模型"。
_KEYED_MODEL_TYPES = {"cloud", "anthropic", "mimo", "gemini", "deepseek", "responses", "custom"}


def has_usable_model() -> bool:
    """是否已有至少一个【填好 key 的云模型】可直接用。

    新用户首次上手引导用：全无 → 欢迎态提示去设置填 key。
    只认 key 型云模型；ollama / claude-code 需本机额外搭建，不计入。
    """
    for i, (_, mtype, _, _) in enumerate(MODEL_LIST):
        if mtype in _KEYED_MODEL_TYPES and not get_model_config_issues(i):
            return True
    return False


def fallback_model_index() -> int:
    """默认模型在列表里找不到时退到哪：第一个填好 key、能直接用的云模型；都没填就第一个云模型
    （启动时照常提示去设置里填 key）；连云模型都没有才是列表第一项。

    以前直接退到列表第一项——那是 Claude Code（要本机装 claude CLI），默认模型名字一改错，
    打开就莫名其妙成了 Claude（backlog：默认模型 fallback 落到 Claude Code）。"""
    keyed = [i for i, (_, mtype, _, _) in enumerate(MODEL_LIST) if mtype in _KEYED_MODEL_TYPES]
    for i in keyed:
        if not get_model_config_issues(i):
            return i
    return keyed[0] if keyed else 0


def model_ready(model_index) -> bool:
    """这个模型现在能不能直接用：填好 key 的云模型，或不需要 key 的本地 / CLI 模型。

    判据与 `get_model_config_issues` 同源（没有配置问题 = 能用），不另维护一份条件。
    """
    return not get_model_config_issues(model_index)


def partition_models() -> tuple[list[int], list[int]]:
    """把 MODEL_LIST 分成 (能直接用的, 还缺配置的) 两组下标，各自保持原顺序。

    界面菜单据此分成"模型"和「更多模型 ›」两段；索引是 MODEL_LIST 下标，
    切换模型 / 查档位都用它，不依赖两段里的相对位置。
    """
    ready, needs_config = [], []
    for i in range(len(MODEL_LIST)):
        (ready if model_ready(i) else needs_config).append(i)
    return ready, needs_config


# 菜单里每个模型下面那行灰字：它属于哪类后端（用户认模型名，未必认类型名）
_MODEL_TYPE_LABELS = {
    "claude-code": "本机 Claude Code CLI",
    "mimo": "MiMo",
    "ollama": "本地 Ollama 模型",
    "cloud": "通义千问",
    "anthropic": "Anthropic",
    "gemini": "Google Gemini",
    "deepseek": "DeepSeek",
    "responses": "Responses API",
    "custom": "自定义模型",
}


def model_type_label(mtype) -> str:
    """模型类型的界面说明；认不出的类型就说"模型"，不显示内部类型名。"""
    return _MODEL_TYPE_LABELS.get(str(mtype or ""), "模型")


_LLM_CACHE = {}


def get_vision_model_index():
    """返回图片识别模型的 index。

    语义：图片识别模型 = 用户在设置里通过 vision_model_id 显式选定的那一个。
    填显示名或 model_id 都行（显示名优先，见 resolve_model_ref）。
    找不到（用户没选 / config 里的名字已删）时返回 -1，UI 据此提示用户去设置里挑一个。
    """
    from .config import VISION_MODEL_ID
    # claude-code 是 CLI 模式，不能当图片识别模型——即便用户手填了也忽略
    return resolve_model_ref(VISION_MODEL_ID, exclude_types=("claude-code",))


def model_supports_images(index) -> bool:
    """这个模型能不能直接收图（用户发的图、工具结果里的截图）。三种情况算能：

    - 用户在设置里选的图片识别模型。比的是**解析后的下标**而不是 model_id：两个模型可能
      共用同一个 model_id（内置 deepseek-flash vs 自定义 ⚙ deepseek-v4.1-flash），只比 id
      会把另一个也算进来；
    - 自定义模型勾了「支持图片输入」；
    - DeepSeek 官方端点上的 flash 模型：2026-12-15 实测 /chat/completions 和 /responses
      两个通道都读得出用户图里和工具结果图里的内容。别的 DeepSeek 模型没实测，不算。

    其余一律不算：给不能看图的模型发图会直接报错，宁可走识图桥接。
    """
    try:
        _, mtype, model_id, _ = MODEL_LIST[index]
    except (IndexError, TypeError):
        return False
    vision_idx = get_vision_model_index()
    if vision_idx >= 0 and vision_idx == index:
        return True
    if mtype == "custom":
        cm = _lookup_custom_model(model_id) or {}
        if cm.get("supports_vision"):
            return True
        base_url = cm.get("base_url", "")
    elif mtype == "deepseek":
        base_url = config.DEEPSEEK_BASE_URL
    elif mtype == "responses":
        base_url = config.RESPONSES_BASE_URL
    else:
        return False
    return _is_deepseek_endpoint(base_url) and "flash" in str(model_id).lower()


def current_model_supports_vision():
    """当前选中的模型能不能直接收图（规则见 model_supports_images）。

    能 → 直接发图，不走识图桥接；不能 → 用设置里的图片识别模型先把图转成文字
    （describe_images_with_vision），没选识图模型时 UI 提示去设置里选。
    """
    return model_supports_images(state.current_model_index)


def check_ollama():
    """检测 Ollama 服务是否可用"""
    try:
        urllib.request.urlopen(config.OLLAMA_BASE_URL, timeout=3)
        return True
    except Exception:
        return False


# ── 思考强度（reasoning effort）──
# 会话存的是档位（off/low/high/max，见 reasoning.py），这里负责"这个模型能表达哪些档位"
# 和"实际发什么参数"。界面的档位菜单按 supported_efforts() 显示。

def supported_efforts(mtype, model_id="", supports_think=True):
    """这种模型类型（自定义模型还要看协议）支持哪些档位；不支持思考返回空元组。

    - responses（含自定义 protocol=responses）：("off", "low", "high", "max")
    - 只能开关、不分档的（ollama）：("off", "on")
    - 不支持思考的（anthropic / mimo / gemini / deepseek / cloud / claude-code 等）：()
    """
    protocol = None
    if mtype == "custom":
        cm = _lookup_custom_model(model_id) or {}
        protocol = (cm.get("protocol") or "openai").lower()
    return _reasoning.supported_efforts(
        mtype, protocol=protocol, supports_thinking=supports_think)


def supported_efforts_for(model_index):
    """按 MODEL_LIST 下标取支持档位（界面菜单用）。下标无效时返回空元组。"""
    try:
        _, mtype, model_id, supports_think = MODEL_LIST[model_index]
    except (IndexError, TypeError):
        return ()
    return supported_efforts(mtype, model_id, supports_think)


def _max_tokens_for(mtype, model_id):
    """按模型给安全的输出额度上限(max_tokens)。

    reasoning 模型(MiMo)思考会吃掉输出 token——8192 常常思考还没结束就到顶、根本轮不到
    吐正文(F12 实测 output 顶在 8192、stop_reason=max_tokens),于是 raw_text 为空、被误报成
    "连接被中断"。所以给 reasoning 模型更高额度。但 Haiku 3.5 等模型**输出上限本身就是 8192**,
    超了会 400,故按模型区分,不能一刀切。
    """
    mid = (model_id or "").lower()
    if mtype == "mimo":
        return 16384                      # MiMo 大型 reasoning,思考耗 token,给足余量
    if mtype == "responses":
        # Responses 协议（DeepSeek V4 等）思考链 token 和正文共用 max_output_tokens 额度
        if "flash" in mid:
            return 16384                  # flash：思考 + 正文，给足余量
        return 32768                      # 未来 v4-pro 等，思考对额度的占用更大
    if mtype == "anthropic":
        if "haiku" in mid:
            return 8192                   # Haiku 3.5 输出上限就是 8192,不能超
        return 16384                      # Sonnet 4 等支持更高
    return 8192                           # 其它 / 自定义保守(不知道对方上限)


# ── M3: 按模型上下文窗口设预算（独立查询函数，不改 MODEL_LIST 四元组结构）──

# key = model_id 包含的子串（先匹配先得），value = 上下文窗口 token 数
_DEFAULT_CONTEXT_WINDOWS = {
    "deepseek": 1_048_576,          # DeepSeek-V4 Flash/Pro 默认 1M(2026-04 起官方全线 1M)
    # 各代命名不一样（claude-3-5-haiku-… / claude-sonnet-4-…），按家族认：逐个写型号漏过
    # 默认清单里的 claude-3-5-haiku，按 6.5 万兜底，早早就开始回收和压缩
    "claude": 200_000,
    "gemini": 1_048_576,
    "mimo-v2-omni": 131_072,        # V2 omni 窗口存疑,保守(预算有 MAX_HISTORY_BUDGET 上限兜底)
    "mimo": 1_048_576,              # MiMo-V2.5/V2.5-Pro/V2-Pro 实测 1M(Token Plan 托管端点支持)
    "qwen": 131_072,
}
_FALLBACK_CONTEXT_WINDOW = 65_536


def context_window_for(mtype: str, model_id: str) -> int:
    """返回模型的上下文窗口大小（token 数）。

    查找顺序：config.json 的 model_context_windows 按 model_id 显式覆盖（最高优先，方便随时
    纠正内置估值）→ custom_models 里配的 context_window → 内置 _DEFAULT_CONTEXT_WINDOWS 表按
    model_id 子串匹配 → 保守默认值。绝不抛异常。
    """
    try:
        # 0) config.json model_context_windows 按 model_id 显式覆盖（最高优先）
        if model_id in config.MODEL_CONTEXT_WINDOWS:
            return int(config.MODEL_CONTEXT_WINDOWS[model_id])
        # 1) 用户在 config.json custom_models 显式覆盖
        for cm in config.CUSTOM_MODELS:
            if cm.get("model_id") == model_id:
                val = cm.get("context_window")
                if val is not None:
                    return int(val)
        if mtype == "ollama":            # 窗口多大是载入时定的，不看模型本来能有多大
            return config.OLLAMA_NUM_CTX
        # 2) 内置映射表（子串匹配）
        mid = (model_id or "").lower()
        for key, cwin in _DEFAULT_CONTEXT_WINDOWS.items():
            if key in mid:
                return cwin
    except Exception:
        pass
    return _FALLBACK_CONTEXT_WINDOW


def _effort_action(mtype, model_id, supports_think, reasoning=None, effort=None):
    """把（旧布尔 reasoning / 新档位 effort）折算成实际动作。

    返回 "off" / "on" / "low" / "high" / "max" / None（该模型不支持思考，忽略这个字段）。
    effort 优先；只给 reasoning 时按旧语义映射（True→high、False→off）；都没给则取当前会话档位。
    """
    if effort is None:
        effort = state.reasoning_effort if reasoning is None else ("high" if reasoning else "off")
    return _reasoning.effective(effort, supported_efforts(mtype, model_id, supports_think))


def _create_llm(model_index=None, reasoning=None, effort=None):
    """根据选择创建 LLM 实例

    reasoning：旧的布尔思考开关（True/False），保留给视觉桥接、标题生成等只关心开关的调用点；
    effort：思考档位（off/low/high/max）。两者都给时以 effort 为准。
    """
    if model_index is None:
        model_index = state.current_model_index

    name, mtype, model_id, supports_think = MODEL_LIST[model_index]
    action = _effort_action(mtype, model_id, supports_think, reasoning, effort)

    # 长超时：深度思考阶段服务端可能数分钟不发 SSE，默认超时容易被中间代理切断
    LONG_TIMEOUT = 1800  # 30 分钟

    if mtype == "ollama":
        kwargs = {"model": model_id, "base_url": config.OLLAMA_BASE_URL, "num_ctx": context_window_for(mtype, model_id)}          # 不说它按 4096 载入
        # 本地模型只有布尔的 reasoning；off 以外一律按"开"
        if action in ("on", "low", "high", "max"):
            kwargs["reasoning"] = True
        return ChatOllama(**kwargs)
    elif mtype == "anthropic":
        return ChatAnthropic(  # type: ignore[call-arg]  # langchain_anthropic pydantic 别名,mypy 桩误报 model/max_tokens
            model=model_id,
            api_key=config.ANTHROPIC_API_KEY,
            max_tokens=_max_tokens_for(mtype, model_id),
            default_request_timeout=LONG_TIMEOUT,
        )
    elif mtype == "mimo":
        return ChatAnthropic(  # type: ignore[call-arg]  # langchain_anthropic pydantic 别名,mypy 桩误报 model/max_tokens
            model=model_id,
            api_key=config.MIMO_API_KEY,
            base_url=config.MIMO_BASE_URL,
            max_tokens=_max_tokens_for(mtype, model_id),
            default_request_timeout=LONG_TIMEOUT,
        )
    elif mtype == "gemini":
        return ChatGoogleGenerativeAI(
            model=model_id,
            google_api_key=config.GOOGLE_API_KEY,
            timeout=LONG_TIMEOUT,
        )
    elif mtype == "deepseek":
        kwargs = {
            "model": model_id,
            "api_key": config.DEEPSEEK_API_KEY,
            "base_url": config.DEEPSEEK_BASE_URL,
            "timeout": LONG_TIMEOUT,
        }
        # Chat Completions 通道不开思考（这个类型没有思考档位）：DeepSeek 所有模型服务端默认开思考，
        # 不显式关就每轮悄悄思考——2026-12-15 实测 deepseek-flash 不传参数时一轮工具调用后思考
        # 1300 token，照样计费、更慢，而 langchain 丢掉 reasoning_content、灵犀发送前也剥掉
        # （images._strip_reasoning_for_deepseek），思考白做。官方文档说带 tools 时不回传会 400，
        # 实测没有触发。以前只在模型名带 "v4" 时关，2026-09 起官方名字是 deepseek-flash，就漏了。
        # 要思考走 responses 通道（有档位、思考原文会回传）。
        kwargs["extra_body"] = _deepseek_no_thinking()
        return ChatOpenAI(**kwargs)
    elif mtype == "responses":
        # OpenAI Responses API 协议（DeepSeek V4-Flash 等挂在 /responses 端点）。
        # ChatOpenAI 的 output_version="responses/v1" 让 LangChain 用 Responses 语义化的
        # 输入 item / 输出 item（reasoning 思考项、function_call 工具、web_search 内置工具，
        # call_id 配对 function_call_output）取代 Chat Completions 的 content/role 那套。
        # system 走 instructions 字段、多轮历史放 input，均交由 SDK 内部处理。
        kwargs = {
            "model": model_id,
            "api_key": config.RESPONSES_API_KEY,
            "base_url": config.RESPONSES_BASE_URL,
            "output_version": "responses/v1",
            "timeout": LONG_TIMEOUT,
        }
        # Responses API 的思考模式由 reasoning.effort 控制（none 关 / low~max 开）。
        # 按会话档位显式下发：off → none（DeepSeek 默认思考，不下发就会每个请求白耗
        # reasoning token），low/high/max 原样发；"on" 只在只支持开关的类型里出现，
        # 这里不会走到（responses 的档位集合是 off/low/high/max）。
        if action == "off":
            kwargs["extra_body"] = {"reasoning": {"effort": "none"}}
        elif action in ("low", "high", "max"):
            kwargs["extra_body"] = {"reasoning": {"effort": action}}
        # 流式里的思考原文 langchain 会丢，补上才能回传（见 responses_reasoning）
        from .responses_reasoning import install as _install_reasoning_text
        _install_reasoning_text()
        return ChatOpenAI(**kwargs)
    elif mtype == "custom":
        # 用户自定义模型：从 config.CUSTOM_MODELS 反查完整配置，按 protocol 选 SDK
        cm = _lookup_custom_model(model_id) or {}
        protocol = (cm.get("protocol") or "openai").lower()
        api_key = cm.get("api_key", "")
        base_url = cm.get("base_url", "")
        if protocol == "anthropic":
            return ChatAnthropic(  # type: ignore[call-arg]  # langchain_anthropic pydantic 别名,mypy 桩误报 model/max_tokens
                model=model_id,
                api_key=api_key,
                base_url=base_url or None,
                max_tokens=_max_tokens_for(mtype, model_id),
                default_request_timeout=LONG_TIMEOUT,
            )
        if protocol == "responses":
            # 自定义 Responses API 端点（OpenAI 官方新模型 / 第三方挂 /responses 的网关）。
            # 与内置 responses provider 同路：output_version="responses/v1" 走语义化格式。
            ckwargs = {
                "model": model_id,
                "api_key": api_key,
                "output_version": "responses/v1",
                "timeout": LONG_TIMEOUT,
            }
            if base_url:
                ckwargs["base_url"] = base_url
            # 思考档位同上：off → none，low/high/max 原样发（仅当该模型支持思考）
            if action == "off":
                ckwargs["extra_body"] = {"reasoning": {"effort": "none"}}
            elif action in ("low", "high", "max"):
                ckwargs["extra_body"] = {"reasoning": {"effort": action}}
            from .responses_reasoning import install as _install_reasoning_text
            _install_reasoning_text()
            return ChatOpenAI(**ckwargs)
        # 默认 OpenAI 兼容协议（适配大多数第三方 API：OpenAI / 月之暗面 /
        # 火山引擎 / 智谱 / 硅基流动 / 自部署 vLLM 等都走这个）
        kwargs = {
            "model": model_id,
            "api_key": api_key,
            "timeout": LONG_TIMEOUT,
        }
        if base_url:
            kwargs["base_url"] = base_url
        if _is_deepseek_endpoint(base_url):
            # 指向 DeepSeek 官方的自定义模型同上：这个协议没有思考档位、也回传不了思考内容，不关就白花思考 token
            kwargs["extra_body"] = _deepseek_no_thinking()
        return ChatOpenAI(**kwargs)
    else:
        kwargs = {
            "model": model_id,
            "api_key": config.CLOUD_API_KEY,
            "base_url": config.CLOUD_BASE_URL,
            "timeout": LONG_TIMEOUT,
        }
        return ChatOpenAI(**kwargs)


_create_llm_uncached = _create_llm


def _deepseek_no_thinking() -> dict:
    """每次给一份新的（extra_body 不共用同一个字典）。"""
    return {"thinking": {"type": "disabled"}}


def _is_deepseek_endpoint(base_url) -> bool:
    """base_url 指向 DeepSeek 官方 API（api.deepseek.com 及其子路径）。"""
    from urllib.parse import urlparse
    try:
        host = (urlparse(str(base_url or "")).hostname or "").lower()
    except ValueError:
        return False
    return host == "api.deepseek.com" or host.endswith(".deepseek.com")


def _create_llm(model_index=None, reasoning=None, effort=None):
    """Create or reuse a LangChain LLM instance for the selected model.

    缓存键包含实际生效的思考动作（off/on/low/high/max/None），所以切档位会拿到另一个实例，
    不会复用旧档位的 llm。
    """
    if model_index is None:
        model_index = state.current_model_index
    _, mtype, model_id, supports_think = MODEL_LIST[model_index]
    # 没显式给 effort 时才回落会话档位（给了 reasoning 布尔的老调用点照旧按开关算）
    action = _effort_action(mtype, model_id, supports_think, reasoning, effort)
    custom = _lookup_custom_model(model_id) if mtype == "custom" else None
    custom_key = None
    if custom:
        custom_key = (
            custom.get("protocol", ""),
            custom.get("api_key", ""),
            custom.get("base_url", ""),
        )
    key = (model_index, mtype, model_id, action, custom_key)
    if key not in _LLM_CACHE:
        _LLM_CACHE[key] = _create_llm_uncached(
            model_index=model_index, reasoning=reasoning, effort=effort)
    return _LLM_CACHE[key]


def _image_content_block_for_model(model_index, path, b64):
    """按指定模型协议构造图片 content block。"""
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    mime = "jpeg" if ext in ("jpg", "jpeg") else (ext or "png")
    name, mtype, model_id, _ = MODEL_LIST[model_index]
    # 判断协议：内置 anthropic/mimo 走 anthropic block；custom 看 protocol 字段
    use_anthropic = mtype in ("anthropic", "mimo")
    if mtype == "custom":
        cm = _lookup_custom_model(model_id) or {}
        use_anthropic = (cm.get("protocol") or "openai").lower() == "anthropic"
    if use_anthropic:
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": f"image/{mime}",
                "data": b64,
            },
        }
    return {
        "type": "image_url",
        "image_url": {"url": f"data:image/{mime};base64,{b64}"},
    }


def describe_images_with_vision(user_text, images, *, as_question=False):
    """用视觉模型把图片转成文本描述，供非视觉强模型继续处理。

    images: [(path, base64), ...]
    as_question：user_text 是调用方写好的完整问题（浏览器截图：直接回答问的那件事），原样
    交给识别模型，不套「只做识别、不回答问题」的通用说明——两段要求打架时识别模型会把整页
    从头描述一遍，问的那行小字反倒没读出来。
    返回: (vision_model_name, description)
    """
    vision_idx = get_vision_model_index()
    if vision_idx < 0:
        raise RuntimeError("没有可用的视觉模型（请在设置里选一个图片识别模型）")

    vision_name = MODEL_LIST[vision_idx][0]
    vision_llm = _create_llm(model_index=vision_idx, reasoning=False)

    content = []
    for path, b64 in images:
        content.append(_image_content_block_for_model(vision_idx, path, b64))

    original_question = (user_text or "").strip() or "用户只上传了图片，没有附加文字。"
    if as_question:
        text = original_question
    else:
        text = (
            "你是图片识别/OCR 助手。请把图片内容转换成给另一个更强文本/代码模型使用的中文上下文。\n"
            "要求：\n"
            "1. 客观描述图片里可见的信息，不要脑补。\n"
            "2. 如果是报错、代码、终端、网页、软件界面或设计稿，优先提取所有关键文字、错误信息、路径、行号、按钮、布局和状态。\n"
            "3. 如果图片里有代码，请尽量按原样抄录关键片段。\n"
            "4. 不要直接解决用户问题，不要写最终答案，只输出识别结果。\n\n"
            f"用户原始问题：{original_question}"
        )
    content.append({"type": "text", "text": text})

    resp = vision_llm.invoke([HumanMessage(content=content)])
    desc = getattr(resp, "content", str(resp))
    if isinstance(desc, list):
        parts = []
        for part in desc:
            if isinstance(part, dict):
                parts.append(part.get("text", ""))
            else:
                parts.append(str(part))
        desc = "\n".join(p for p in parts if p)
    return vision_name, str(desc).strip()
