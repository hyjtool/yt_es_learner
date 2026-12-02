import difflib
import html
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from typing import List, Dict, Optional, Tuple
from urllib.parse import urlparse, parse_qs

# HuggingFace 网络设置：必须在导入 transformers 之前设置。
# 模型已缓存时直接离线加载，避免国内网络反复重试超时；未缓存时走国内镜像。
_HF_MODEL_CACHE = os.path.join(
    os.path.expanduser("~"), ".cache", "huggingface", "hub",
    "models--oliverguhr--fullstop-punctuation-multilang-large",
)


def _model_cache_ready() -> bool:
    """缓存目录存在不代表权重已下完（可能只下了半截），要求快照里真的有权重文件。"""
    snap_root = os.path.join(_HF_MODEL_CACHE, "snapshots")
    if not os.path.isdir(snap_root):
        return False
    for snap in os.listdir(snap_root):
        snap_dir = os.path.join(snap_root, snap)
        if not os.path.isfile(os.path.join(snap_dir, "config.json")):
            continue
        if any(
            os.path.isfile(os.path.join(snap_dir, f))
            for f in ("model.safetensors", "pytorch_model.bin")
        ):
            return True
    return False


if _model_cache_ready():
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
else:
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")

try:
    import msvcrt
except ImportError:
    msvcrt = None

try:
    from youtube_transcript_api import YouTubeTranscriptApi
    from youtube_transcript_api._errors import TranscriptsDisabled, NoTranscriptFound
    from youtube_transcript_api.proxies import GenericProxyConfig
    import yt_dlp
except ImportError as e:
    print("缺少必要依赖，请双击运行「一键安装.bat」，或手动执行：")
    print(f"  {sys.executable} -m pip install youtube-transcript-api yt-dlp deepmultilingualpunctuation")
    print(f"  错误详情: {e}")
    sys.exit(1)


def _retry_call(fn, *args, attempts: int = 4, delay: float = 1.5, label: str = "", **kwargs):
    """代理线路抖动时 YouTube 常偶发 502 / SSL EOF，这里做指数退避重试。

    字幕不存在、字幕被关闭这类"确定性错误"不重试，直接抛给上层处理。
    """
    last_exc: Optional[Exception] = None
    for i in range(attempts):
        try:
            return fn(*args, **kwargs)
        except (TranscriptsDisabled, NoTranscriptFound):
            raise
        except Exception as e:
            last_exc = e
            if i < attempts - 1:
                print(f"\n   ↻ {label}失败（{type(e).__name__}），{delay:.1f} 秒后重试 {i + 1}/{attempts - 1} ...",
                      end=" ", flush=True)
                time.sleep(delay)
                delay *= 2
    assert last_exc is not None
    raise last_exc

# 真正使用时再导入 deepmultilingualpunctuation（torch 导入很慢，不拖慢菜单启动）
PunctuationModel = None
DEEP_PUNCT_IMPORT_ERROR = ""

# ================= 默认配置区 =================
DEFAULT_PROXY = "http://127.0.0.1:10808"
DEFAULT_FORMAT = "html"  # 默认 "html"，可选 "txt"

# 1. 本地专用标点模型（deepmultilingualpunctuation，优先使用）
DEEP_PUNCT_CHUNK_CHARS = 700  # 单次送入 PunctuationModel 的最大字符数

# 2. 备用云端接口（OpenAI 兼容格式；本地模型不可用或失败时自动尝试）
CLOUD_API_URL = ""
CLOUD_API_KEY = ""
CLOUD_MODEL = ""
CHUNK_MAX_CHARS = 900

LANG_GROUPS = {
    "es": ["es", "es-ES", "es-419", "es-MX", "es-US"],
    "en": ["en", "en-US", "en-GB"],
}

# 兜底分句与段落参数
PAUSE_SENTENCE_SEC = 1.35    # 本地规则兜底：停顿超过该秒数且当前句够长时断句
MIN_CHARS_FOR_PAUSE = 45     # 本地规则兜底：触发停顿断句的最小字符数
SOFT_MAX_SENT_CHARS = 135    # 本地规则兜底：无标点长句软上限
HARD_MAX_SENT_CHARS = 190    # 本地规则兜底：单句硬上限
SENTENCES_PER_BLOCK = 4      # 每几句聚合成一个自然段落
# ==============================================

ES_CLAUSE_STARTERS = (
    "pero", "entonces", "bueno", "pues", "además", "sin embargo",
    "por eso", "así que", "o sea", "es decir", "por ejemplo",
    "de hecho", "en realidad", "al final", "por otro lado",
    "mientras tanto", "sin duda", "claro que", "también",
)

ES_QUESTION_STARTERS = (
    "qué", "cómo", "por qué", "cuándo", "dónde", "adónde",
    "quién", "quiénes", "cuál", "cuáles", "cuánto", "cuánta",
    "cuántos", "cuántas",
)

EN_CLAUSE_STARTERS = (
    "but", "so", "however", "actually", "basically", "meanwhile",
    "for example", "in fact", "therefore", "on the other hand",
    "anyway", "well", "also", "then",
)

EN_QUESTION_STARTERS = (
    "what", "how", "why", "when", "where", "who", "whom",
    "whose", "which", "do you", "did you", "can you", "could you",
    "would you", "is it", "are you", "have you",
)

HAS_END_PUNCT_RE = re.compile(r"[.!?…]+[\"'»”)\]]*$")
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?…])\s+")

_DEEP_PUNCT_MODEL: Optional["PunctuationModel"] = None
_DEEP_PUNCT_FAILED = False

_VC_DLLS = (
    "vcruntime140.dll", "vcruntime140_1.dll", "vcruntime140_threads.dll",
    "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
    "msvcp140_atomic_wait.dll",
)


def _ensure_torch_dlls() -> None:
    """Windows 下自动把 VC++ 运行库 DLL 补到 torch\\lib，无需管理员权限。"""
    if os.name != "nt":
        return
    try:
        spec = importlib.util.find_spec("torch")
        if not spec or not spec.submodule_search_locations:
            return
        torch_lib = os.path.join(next(iter(spec.submodule_search_locations)), "lib")
        if not os.path.isdir(torch_lib):
            return
        if all(os.path.exists(os.path.join(torch_lib, d)) for d in _VC_DLLS):
            return
    except Exception:
        return

    def copy_from_sources() -> None:
        sources = [
            sys.prefix,
            os.path.join(sys.prefix, "Scripts"),
            os.path.dirname(sys.executable),
        ]
        site_roots = [
            os.path.join(sys.prefix, "Lib", "site-packages"),
            os.path.join(os.path.dirname(sys.executable), "Lib", "site-packages"),
        ]
        for root in site_roots:
            if not os.path.isdir(root):
                continue
            for name in os.listdir(root):
                if name.lower().startswith("msvc_runtime-"):
                    data_dir = os.path.join(root, name, "data", "data")
                    sources.append(data_dir)
                    sources.append(os.path.join(data_dir, "Scripts"))
        for dll in _VC_DLLS:
            target = os.path.join(torch_lib, dll)
            if os.path.exists(target):
                continue
            for src_dir in sources:
                src = os.path.join(src_dir, dll)
                if os.path.isfile(src):
                    try:
                        shutil.copy2(src, target)
                        break
                    except OSError:
                        pass

    copy_from_sources()
    if not all(os.path.exists(os.path.join(torch_lib, d)) for d in _VC_DLLS):
        print("  ⏳ 正在自动安装 VC++ 运行库（仅首次，约 1 分钟）...")
        try:
            try:
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-q", "msvc-runtime",
                     "-i", "https://pypi.tuna.tsinghua.edu.cn/simple"],
                    check=True, timeout=300,
                )
            except Exception:
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-q", "msvc-runtime"],
                    check=True, timeout=300,
                )
            copy_from_sources()
        except Exception as e:
            print(f"  ⚠️ 自动安装运行库失败: {e}")
            print("     请手动安装: https://aka.ms/vs/17/release/vc_redist.x64.exe")


def _warn_deep_punct(reason: str) -> None:
    """模型不可用时只提示一次，并给出可操作的修复建议。"""
    global _DEEP_PUNCT_FAILED
    _DEEP_PUNCT_FAILED = True
    print("  ⚠️ 本地标点模型不可用，已自动改用备用方案。")
    print(f"     原因: {reason}")
    if os.name == "nt" and ("shm.dll" in reason or "vcruntime" in reason.lower()):
        print("     这是 VC++ 运行库缺失/过旧导致，请安装最新版 x64 运行库后重启:")
        print("     https://aka.ms/vs/17/release/vc_redist.x64.exe")


def get_deep_punct_model() -> Optional["PunctuationModel"]:
    """懒加载并复用 PunctuationModel 实例；失败时降级而不中断程序。"""
    global _DEEP_PUNCT_MODEL, _DEEP_PUNCT_FAILED, PunctuationModel, DEEP_PUNCT_IMPORT_ERROR
    if _DEEP_PUNCT_FAILED:
        return None
    if _DEEP_PUNCT_MODEL is not None:
        return _DEEP_PUNCT_MODEL

    if PunctuationModel is None and not DEEP_PUNCT_IMPORT_ERROR:
        _ensure_torch_dlls()
        try:
            from deepmultilingualpunctuation import PunctuationModel as _PunctuationModel

            PunctuationModel = _PunctuationModel
        except Exception as e:  # 不仅是 ImportError：缺 DLL 时是 OSError
            DEEP_PUNCT_IMPORT_ERROR = f"{type(e).__name__}: {e}"
    if PunctuationModel is None:
        _warn_deep_punct(DEEP_PUNCT_IMPORT_ERROR or "deepmultilingualpunctuation 未安装")
        return None

    try:
        # transformers 5.x 移除了 grouped_entities 参数，直接走兼容构造，
        # 避免先失败再重试导致权重被加载两次
        import transformers

        tf_major = int(str(transformers.__version__).split(".")[0])
    except Exception:
        tf_major = 0

    try:
        if tf_major >= 5:
            from transformers import pipeline
            from transformers.utils import logging as hf_logging

            # 关掉 "Loading weights" 进度条，免得把菜单提示冲乱
            hf_logging.disable_progress_bar()

            class _CompatPunctuationModel(PunctuationModel):
                def __init__(self):
                    self.pipe = pipeline(
                        "ner", "oliverguhr/fullstop-punctuation-multilang-large"
                    )

            _DEEP_PUNCT_MODEL = _CompatPunctuationModel()
        else:
            _DEEP_PUNCT_MODEL = PunctuationModel()
    except Exception as e:
        _warn_deep_punct(f"{type(e).__name__}: {e}")
        return None

    return _DEEP_PUNCT_MODEL


def add_es_leading_question_mark(text: str) -> str:
    """为以 ? 结尾且以西语疑问词开头的句子补全句首 ¿"""
    parts = SENTENCE_SPLIT_RE.split(text.strip())
    out: List[str] = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if p.endswith("?") and not p.startswith("¿"):
            low = p.lstrip("\"'«“(").lower()
            if any(low == q or low.startswith(q + " ") or low.startswith(q + ",") for q in ES_QUESTION_STARTERS):
                p = "¿" + p
        out.append(p)
    return " ".join(out)


def read_line_or_esc(prompt: str) -> Optional[str]:
    """
    读取一行输入；若按下 Esc 键则返回 None。
    支持退格键、中文输入及非 Windows 环境的 b 返回回退。
    """
    if msvcrt is None or not sys.stdin.isatty():
        try:
            val = input(prompt).strip()
        except EOFError:
            # 输入流被关闭（例如被管道/计划任务调用），当作"返回"处理，不要崩栈
            print()
            return None
        if val.lower() in ("b", "back"):
            return None
        return val

    sys.stdout.write(prompt)
    sys.stdout.flush()

    chars: List[str] = []
    while True:
        ch = msvcrt.getwch()

        if ch == "\x1b":
            print()
            return None

        if ch in ("\r", "\n"):
            print()
            return "".join(chars).strip()

        if ch == "\x08":
            if chars:
                chars.pop()
                sys.stdout.write("\b \b")
                sys.stdout.flush()
            continue

        if ch in ("\x00", "\xe0"):
            if msvcrt.kbhit():
                msvcrt.getwch()
            continue

        if ch == "\x03":
            print()
            raise KeyboardInterrupt

        if ch.isprintable():
            chars.append(ch)
            sys.stdout.write(ch)
            sys.stdout.flush()


def extract_video_id(url: str) -> Optional[str]:
    url = url.strip()
    if re.match(r"^[a-zA-Z0-9_-]{11}$", url):
        return url
    parsed = urlparse(url)
    if parsed.hostname in ("youtu.be", "www.youtu.be"):
        return parsed.path.lstrip("/")[:11]
    if parsed.hostname in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        if parsed.path == "/watch":
            return parse_qs(parsed.query).get("v", [None])[0]
        if parsed.path.startswith(("/embed/", "/v/", "/shorts/")):
            return parsed.path.split("/")[2][:11]
    return None


def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name).strip()


def clean_fragment(text: str) -> str:
    text = text.replace("\n", " ")
    text = re.sub(r"\[[^\]]*\]|\([^\)]*\)", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def merge_raw_fragments(raw_subs: List[Dict]) -> str:
    parts: List[str] = []
    for item in raw_subs:
        frag = clean_fragment(item.get("text", ""))
        if frag and (not parts or parts[-1] != frag):
            parts.append(frag)
    return re.sub(r"\s+", " ", " ".join(parts)).strip()


def starts_with_phrase(text: str, phrases: tuple) -> bool:
    low = text.lstrip("¿¡\"'«“(").lower()
    for p in phrases:
        if low == p or low.startswith(p + " ") or low.startswith(p + ","):
            return True
    return False


def capitalize_sentence(text: str) -> str:
    if not text:
        return text
    if text[0] in ("¿", "¡") and len(text) > 1:
        return text[0] + text[1].upper() + text[2:]
    return text[0].upper() + text[1:]


def finalize_sentence(raw_sent: str, lang: str, auto_punct: bool) -> str:
    s = re.sub(r"\s+", " ", raw_sent).strip()
    s = re.sub(r"\s+([,.;:!?…])", r"\1", s)
    s = re.sub(r"(¿|¡)\s+", r"\1", s)
    if not s:
        return ""

    if auto_punct:
        if lang == "es":
            if starts_with_phrase(s, ES_QUESTION_STARTERS):
                if not s.startswith("¿"):
                    s = "¿" + s
                if not HAS_END_PUNCT_RE.search(s):
                    s = s.rstrip(",;:") + "?"
            elif not HAS_END_PUNCT_RE.search(s):
                s = s.rstrip(",;:") + "."
        else:
            if starts_with_phrase(s, EN_QUESTION_STARTERS):
                if not HAS_END_PUNCT_RE.search(s):
                    s = s.rstrip(",;:") + "?"
            elif not HAS_END_PUNCT_RE.search(s):
                s = s.rstrip(",;:") + "."
    else:
        if not HAS_END_PUNCT_RE.search(s):
            s = s.rstrip(",;:") + "."

    return capitalize_sentence(s)


def split_text_into_chunks(text: str, max_chars: int) -> List[str]:
    words = text.split()
    if not words:
        return []

    chunks: List[str] = []
    cur: List[str] = []
    cur_len = 0

    for w in words:
        add_len = len(w) + (1 if cur else 0)
        if cur and cur_len + add_len > max_chars:
            chunks.append(" ".join(cur))
            cur = [w]
            cur_len = len(w)
        else:
            cur.append(w)
            cur_len += add_len

    if cur:
        chunks.append(" ".join(cur))

    return chunks


def _word_sequence(text: str) -> List[str]:
    """提取纯词序列，用于校验模型是否偷偷改写/翻译了原文。"""
    return [w.lower() for w in re.findall(r"[\w']+", text, flags=re.UNICODE)]


def sentences_to_paragraphs(merged_text: str, lang: str) -> List[str]:
    cleaned = re.sub(r"\s+", " ", merged_text).strip()
    cleaned = re.sub(r"\s+([,.;:!?…])", r"\1", cleaned)
    cleaned = re.sub(r"(¿|¡)\s+", r"\1", cleaned)

    raw_sents = SENTENCE_SPLIT_RE.split(cleaned)
    sentences: List[str] = []
    for s in raw_sents:
        s_clean = finalize_sentence(s, lang=lang, auto_punct=False)
        if s_clean:
            sentences.append(s_clean)

    if not sentences:
        return []

    return [
        " ".join(sentences[i : i + SENTENCES_PER_BLOCK])
        for i in range(0, len(sentences), SENTENCES_PER_BLOCK)
    ]


def punctuate_with_deep_model(raw_full: str, lang: str) -> Optional[List[str]]:
    """使用 deepmultilingualpunctuation 本地模型补标点并分组"""
    model = get_deep_punct_model()
    if model is None or not raw_full:
        return None

    chunks = split_text_into_chunks(raw_full, DEEP_PUNCT_CHUNK_CHARS)
    restored_parts: List[str] = []

    for ch in chunks:
        try:
            res = model.restore_punctuation(ch).strip()
        except Exception as e:
            _warn_deep_punct(f"{type(e).__name__}: {e}（模型推理阶段）")
            return None
        if not res:
            return None
        # 该模型常把句子边界输出成连字符（sol- salimos），规范成句号
        res = re.sub(
            r"(?<=[a-záéíóúüñ])\s*-\s+(?=[a-záéíóúüñ¿¡])",
            ". ",
            res,
            flags=re.IGNORECASE,
        )
        if lang == "es":
            res = add_es_leading_question_mark(res)
        restored_parts.append(res)

    return sentences_to_paragraphs(" ".join(restored_parts), lang=lang)


def build_opener(proxy: str, use_proxy: bool = True) -> urllib.request.OpenerDirector:
    if use_proxy and proxy:
        proxy_handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy})
        return urllib.request.build_opener(proxy_handler)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call_chat_punctuate_chunk(
    chunk: str,
    lang: str,
    api_url: str,
    api_key: str,
    model: str,
    proxy: str,
    allow_proxy: bool,
    timeout: int = 35,
) -> Optional[str]:
    """备用云端接口：调用 OpenAI 兼容聊天接口补全标点"""
    if not api_url or not model or not chunk.strip():
        return None

    lang_name = "Spanish" if lang == "es" else "English"
    if lang == "es":
        demo_in = "hoy hace mucho sol salimos al parque y despues cenamos en casa"
        demo_out = "Hoy hace mucho sol. Salimos al parque y después cenamos en casa."
    else:
        demo_in = "today is sunny we went to the park and then had dinner at home"
        demo_out = "Today is sunny. We went to the park and then had dinner at home."
    system_prompt = (
        f"You are a punctuation restoration assistant for {lang_name} transcripts. "
        "Add natural punctuation (commas, periods, question marks, exclamation marks; "
        "and ¿ / ¡ for Spanish when appropriate) and capitalize sentence starts. "
        "Do NOT translate, paraphrase, summarize, or change the words. "
        "Do NOT add or remove any word, even filler words. "
        "Output ONLY the punctuated text with no extra commentary.\n"
        f"Example input: {demo_in}\n"
        f"Example output: {demo_out}"
    )

    payload = {
        "model": model,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": chunk},
        ],
    }

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    opener = build_opener(proxy, use_proxy=allow_proxy)
    req = urllib.request.Request(
        api_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with opener.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"].strip()
            content = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", content).strip()
            return content or None
    except Exception:
        return None


def punctuate_via_cloud(raw_full: str, lang: str, proxy: str) -> Optional[List[str]]:
    if not CLOUD_API_URL or not CLOUD_MODEL or not raw_full:
        return None

    chunks = split_text_into_chunks(raw_full, CHUNK_MAX_CHARS)
    restored_chunks: List[str] = []

    for ch in chunks:
        res = call_chat_punctuate_chunk(
            chunk=ch,
            lang=lang,
            api_url=CLOUD_API_URL,
            api_key=CLOUD_API_KEY,
            model=CLOUD_MODEL,
            proxy=proxy,
            allow_proxy=True,
        )
        if not res:
            return None
        expected = _word_sequence(ch)
        actual = _word_sequence(res)
        similarity = difflib.SequenceMatcher(None, expected, actual).ratio()
        if not actual or similarity < 0.82:
            print(f"  ⚠️ 备用接口返回内容与原文差异过大（相似度 {similarity:.0%}），已放弃。")
            return None
        restored_chunks.append(res)

    return sentences_to_paragraphs(" ".join(restored_chunks), lang=lang)


def segment_and_punctuate_local(raw_subs: Optional[List[Dict]], lang: str) -> List[str]:
    """本地启发式标点补全与分句（最终离线兜底）"""
    if not raw_subs:
        return []

    cleaned_items = []
    total_chars = 0
    punct_count = 0

    for item in raw_subs:
        frag = clean_fragment(item.get("text", ""))
        if not frag:
            continue
        start = float(item.get("start", 0.0))
        duration = float(item.get("duration", 1.5))
        cleaned_items.append((start, start + duration, frag))
        total_chars += len(frag)
        punct_count += len(re.findall(r"[.!?。！？]", frag))

    if not cleaned_items:
        return []

    auto_punct = (punct_count == 0) or (total_chars / max(1, punct_count) > 180)
    clause_starters = ES_CLAUSE_STARTERS if lang == "es" else EN_CLAUSE_STARTERS
    question_starters = ES_QUESTION_STARTERS if lang == "es" else EN_QUESTION_STARTERS

    sentences: List[str] = []
    buf: List[str] = []
    last_end: Optional[float] = None

    for start, end, frag in cleaned_items:
        if buf and buf[-1] == frag:
            last_end = max(last_end or end, end)
            continue

        if not buf:
            buf = [frag]
            last_end = end
            if not auto_punct and HAS_END_PUNCT_RE.search(frag) and len(frag) >= 16:
                sentences.append(finalize_sentence(frag, lang, auto_punct))
                buf = []
                last_end = None
            continue

        cur_joined = " ".join(buf)
        cur_len = len(cur_joined)
        gap = max(0.0, start - (last_end if last_end is not None else start))

        should_split = False
        if gap >= PAUSE_SENTENCE_SEC and cur_len >= MIN_CHARS_FOR_PAUSE:
            should_split = True
        elif (
            auto_punct
            and cur_len >= 28
            and starts_with_phrase(frag, question_starters)
            and not starts_with_phrase(cur_joined, question_starters)
        ):
            should_split = True
        elif cur_len >= SOFT_MAX_SENT_CHARS and starts_with_phrase(frag, clause_starters):
            should_split = True
        elif cur_len + 1 + len(frag) > HARD_MAX_SENT_CHARS:
            should_split = True

        if should_split:
            sentences.append(finalize_sentence(cur_joined, lang, auto_punct))
            buf = [frag]
            last_end = end
        else:
            if (
                auto_punct
                and 35 <= cur_len < SOFT_MAX_SENT_CHARS
                and starts_with_phrase(frag, clause_starters)
                and not buf[-1].endswith((",", ".", "!", "?", ";", ":"))
            ):
                buf[-1] = buf[-1] + ","
            buf.append(frag)
            last_end = max(last_end or end, end)

            joined_now = " ".join(buf)
            if HAS_END_PUNCT_RE.search(joined_now) and len(joined_now) >= 16:
                sentences.append(finalize_sentence(joined_now, lang, auto_punct))
                buf = []
                last_end = None

    if buf:
        final_s = finalize_sentence(" ".join(buf), lang, auto_punct)
        if final_s:
            sentences.append(final_s)

    return [
        " ".join(sentences[i : i + SENTENCES_PER_BLOCK])
        for i in range(0, len(sentences), SENTENCES_PER_BLOCK)
    ]


def prepare_paragraphs(raw_subs: Optional[List[Dict]], lang: str, proxy: str) -> Tuple[List[str], str]:
    """
    优先级：
    1. deepmultilingualpunctuation 本地模型
    2. 备用云端接口
    3. 本地规则分句兜底
    """
    if not raw_subs:
        return [], "无"

    raw_full = merge_raw_fragments(raw_subs)

    deep_paras = punctuate_with_deep_model(raw_full=raw_full, lang=lang)
    if deep_paras:
        return deep_paras, "deepmultilingualpunctuation"

    cloud_paras = punctuate_via_cloud(raw_full=raw_full, lang=lang, proxy=proxy)
    if cloud_paras:
        return cloud_paras, f"云端接口 ({CLOUD_MODEL})"

    rule_paras = segment_and_punctuate_local(raw_subs, lang=lang)
    return rule_paras, "本地规则分句"


def get_video_title(url: str, proxy: str) -> str:
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
    }
    if proxy:
        ydl_opts["proxy"] = proxy

    def _extract() -> str:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            return info.get("title", "YouTube_Video")

    try:
        return _retry_call(_extract, attempts=3, label="获取视频标题")
    except Exception:
        return "YouTube_Video"


def fetch_existing_transcript(transcript_list, lang_codes: List[str]) -> Optional[List[Dict]]:
    """优先获取现有人工字幕，其次自动生成字幕"""
    try:
        transcript = transcript_list.find_manually_created_transcript(lang_codes)
        return _retry_call(transcript.fetch, label="下载字幕").to_raw_data()
    except NoTranscriptFound:
        pass

    try:
        transcript = transcript_list.find_generated_transcript(lang_codes)
        return _retry_call(transcript.fetch, label="下载字幕").to_raw_data()
    except NoTranscriptFound:
        pass

    return None


def fetch_translated_transcript(transcript_list, target_codes: List[str]) -> Optional[List[Dict]]:
    """通过 YouTube 自带 t.translate() 获取目标语言字幕"""
    for t in transcript_list:
        if t.is_translatable:
            for code in target_codes:
                try:
                    translated = _retry_call(t.translate, code, label="获取翻译字幕")
                    return _retry_call(translated.fetch, label="下载翻译字幕").to_raw_data()
                except Exception:
                    continue
    return None


def build_transcript_api(proxy: str) -> YouTubeTranscriptApi:
    if proxy:
        proxy_cfg = GenericProxyConfig(http_url=proxy, https_url=proxy)
        return YouTubeTranscriptApi(proxy_config=proxy_cfg)
    return YouTubeTranscriptApi()


def save_as_txt(
    filepath: str,
    title: str,
    video_id: str,
    meta_desc: str,
    es_paras: List[str],
    en_paras: List[str],
):
    lines = [
        title,
        f"https://www.youtube.com/watch?v={video_id}",
        meta_desc,
        "=" * 60,
        "",
        "[ES 全文]",
        "",
        "\n\n".join(es_paras),
    ]

    if en_paras:
        lines.extend([
            "",
            "",
            "=" * 60,
            "",
            "[EN 全文]",
            "",
            "\n\n".join(en_paras),
        ])

    lines.append("")
    with open(filepath, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def save_as_html(
    filepath: str,
    title: str,
    video_id: str,
    meta_desc: str,
    es_paras: List[str],
    en_paras: List[str],
):
    safe_title = html.escape(title)
    watch_url = f"https://www.youtube.com/watch?v={video_id}"
    safe_url = html.escape(watch_url)
    safe_meta = html.escape(meta_desc)

    es_html_blocks = "\n      ".join(f"<p>{html.escape(p)}</p>" for p in es_paras)

    en_section = ""
    if en_paras:
        en_html_blocks = "\n      ".join(f"<p>{html.escape(p)}</p>" for p in en_paras)
        en_section = f"""
    <section class="card">
      <div class="label en-label">EN 全文</div>
      <div class="prose en-text">
      {en_html_blocks}
      </div>
    </section>"""

    doc = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{safe_title} - 西英全文对照</title>
  <style>
    :root {{
      --bg: #f5f7fa;
      --card: #ffffff;
      --text: #1c2127;
      --muted: #57606a;
      --accent: #0969da;
      --border: #e5e7eb;
    }}
    body {{
      margin: 0;
      padding: 32px 18px 80px;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
      line-height: 1.85;
    }}
    .wrap {{
      max-width: 820px;
      margin: 0 auto;
    }}
    header {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 20px 24px;
      margin-bottom: 18px;
    }}
    h1 {{
      margin: 0 0 8px;
      font-size: 1.3rem;
    }}
    .meta {{
      font-size: 0.9rem;
      color: var(--muted);
      display: flex;
      flex-wrap: wrap;
      gap: 16px;
    }}
    .meta a {{
      color: var(--accent);
      text-decoration: none;
    }}
    .meta a:hover {{
      text-decoration: underline;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 22px 26px;
      margin-bottom: 18px;
    }}
    .label {{
      display: inline-block;
      font-size: 0.78rem;
      font-weight: 700;
      padding: 2px 8px;
      border-radius: 4px;
      margin-bottom: 14px;
      background: #eef4ff;
      color: var(--accent);
    }}
    .en-label {{
      background: #f3f4f6;
      color: #4b5563;
    }}
    .prose p {{
      margin: 0 0 1em;
      font-size: 1.06rem;
      color: var(--text);
    }}
    .prose p:last-child {{
      margin-bottom: 0;
    }}
    .en-text p {{
      font-size: 0.98rem;
      color: var(--muted);
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>{safe_title}</h1>
      <div class="meta">
        <span><a href="{safe_url}" target="_blank" rel="noopener">打开原视频</a></span>
        <span>{safe_meta}</span>
      </div>
    </header>
    <main>
      <section class="card">
        <div class="label">ES 全文</div>
        <div class="prose">
      {es_html_blocks}
        </div>
      </section>{en_section}
    </main>
  </div>
</body>
</html>
"""
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(doc)


def process_video(url: str, proxy: str, out_format: str):
    video_id = extract_video_id(url)
    if not video_id:
        print("❌ 无法识别有效的 YouTube 视频链接，请检查后重试。\n")
        return

    print(f"⏳ 正在解析视频信息 (ID: {video_id})...")
    title = get_video_title(f"https://www.youtube.com/watch?v={video_id}", proxy)
    print(f"📺 视频标题: {title}")

    api = build_transcript_api(proxy)
    try:
        transcript_list = _retry_call(api.list, video_id, label="获取字幕列表")
    except TranscriptsDisabled:
        print("❌ 该视频已禁用字幕功能。\n")
        return
    except Exception as e:
        print(f"❌ 获取字幕列表失败（请检查网络或代理设置）: {e}\n")
        return

    print("   正在提取西班牙语 (ES)...", end=" ")
    raw_es = fetch_existing_transcript(transcript_list, LANG_GROUPS["es"])
    if not raw_es:
        raw_es = fetch_translated_transcript(transcript_list, LANG_GROUPS["es"])
    if not raw_es:
        print("⚠️ 未找到")
        print("❌ 未能获取到可用的西班牙语字幕。\n")
        return
    print(f"✅ 成功 (原始 {len(raw_es)} 条)")

    print("   正在提取英语 (EN)...", end=" ")
    raw_en = fetch_existing_transcript(transcript_list, LANG_GROUPS["en"])
    en_source = "自带字幕"
    if not raw_en:
        raw_en = fetch_translated_transcript(transcript_list, LANG_GROUPS["en"])
        en_source = "t.translate 翻译"
    if raw_en:
        print(f"✅ 成功 ({en_source}，{len(raw_en)} 条)")
    else:
        print("⚠️ 未找到（将仅输出西班牙语全文）")

    first_load = _DEEP_PUNCT_MODEL is None and not _DEEP_PUNCT_FAILED
    hint = "（首次加载本地模型约需 30-60 秒）" if first_load else ""
    print(f"   正在补全标点与分句{hint}...", end=" ")
    es_paras, es_punct_mode = prepare_paragraphs(raw_es, lang="es", proxy=proxy)
    en_paras, _ = prepare_paragraphs(raw_en, lang="en", proxy=proxy) if raw_en else ([], "无")
    print(f"✅ ({es_punct_mode})：西语 {len(es_paras)} 段落" + (f" | 英语 {len(en_paras)} 段落" if en_paras else ""))

    safe_title = sanitize_filename(title)
    en_label = f"{en_source}" if raw_en else "无"
    meta_desc = f"ES / EN ({en_label}) · 标点处理: {es_punct_mode}"

    if out_format == "txt":
        output_filename = f"{safe_title}_西英全文.txt"
        save_as_txt(output_filename, title, video_id, meta_desc, es_paras, en_paras)
    else:
        output_filename = f"{safe_title}_西英全文.html"
        save_as_html(output_filename, title, video_id, meta_desc, es_paras, en_paras)

    print(f"\n🎉 提取完成！已生成阅读文件: {os.path.abspath(output_filename)}\n")


def extract_loop(proxy: str, out_format: str):
    while True:
        print("-" * 55)
        url = read_line_or_esc("请输入 YouTube 视频网址 (按 Esc 返回主菜单): ")
        if url is None:
            print("已返回主菜单。\n")
            break
        if not url:
            continue
        process_video(url, proxy, out_format)


def configure_proxy(current_proxy: str) -> str:
    print("\n--- 配置代理 ---")
    print(f"当前代理: {current_proxy if current_proxy else '未设置（使用系统默认网络）'}")
    print(f"默认推荐: {DEFAULT_PROXY}")
    val = read_line_or_esc("输入新代理，输入 none 清空，回车保持，按 Esc 返回: ")
    if val is None:
        print("已取消修改，返回主菜单。\n")
        return current_proxy
    if not val:
        return current_proxy
    if val.lower() in ("none", "clear", "off"):
        print("✅ 已清空代理设置。\n")
        return ""
    print(f"✅ 代理已更新为: {val}\n")
    return val


def configure_format(current_format: str) -> str:
    print("\n--- 修改输出格式 ---")
    print(f"当前格式: {current_format.upper()}")
    print("  1. html (网页全文对照，默认)")
    print("  2. txt  (纯文本全文对照)")
    choice = read_line_or_esc("请选择 (1/2 或 html/txt)，回车保持，按 Esc 返回: ")
    if choice is None:
        print("已取消修改，返回主菜单。\n")
        return current_format
    choice_low = choice.lower()
    if not choice_low:
        return current_format
    if choice_low in ("1", "html"):
        print("✅ 输出格式已切换为: HTML\n")
        return "html"
    if choice_low in ("2", "txt"):
        print("✅ 输出格式已切换为: TXT\n")
        return "txt"
    print("⚠️ 无效输入，保持当前格式不变。\n")
    return current_format


def main():
    proxy = DEFAULT_PROXY
    out_format = DEFAULT_FORMAT

    try:
        while True:
            print("=" * 55)
            print("   YouTube 西英全文字幕提取工具")
            print(f"   当前代理: {proxy or '无'} | 输出格式: {out_format.upper()}")
            print("=" * 55)
            print("  1. 开始提取字幕")
            print("  2. 配置代理")
            print("  3. 修改输出格式")
            print("  0. 退出 (或按 Esc)")
            print("-" * 55)

            choice = read_line_or_esc("请选择功能 (1/2/3/0，按 Esc 退出): ")
            if choice is None or choice.lower() in ("0", "q", "quit", "exit"):
                print("已退出程序。")
                break
            if choice == "1":
                extract_loop(proxy, out_format)
            elif choice == "2":
                proxy = configure_proxy(proxy)
            elif choice == "3":
                out_format = configure_format(out_format)
            elif choice == "":
                continue
            else:
                print("⚠️ 请输入有效选项 (1 / 2 / 3 / 0)。")
    except KeyboardInterrupt:
        print("\n已退出程序。")


if __name__ == "__main__":
    main()