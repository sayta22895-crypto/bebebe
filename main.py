import base64
import hashlib
import importlib
import mimetypes
import os
import platform
import re
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional

import pyautogui
import pyttsx3
import requests
import urllib3
from pynput import keyboard


@dataclass(frozen=True)
class AppConfig:
    ai_provider: str
    gigachat_api_key: str
    gigachat_credentials: str
    gigachat_scope: str
    gigachat_auth_url: str
    gigachat_model: str
    gigachat_vision_model: str
    gigachat_base_url: str
    deepseek_api_key: str
    deepseek_model: str
    deepseek_base_url: str
    gemini_api_key: str
    gemini_model: str
    gemini_base_url: str
    gemini_timeout_s: float
    gemini_retries: int
    gemini_retry_backoff_s: float
    # Опциональные прокси только для Gemini.
    # HTTP(S): http://host:port (GEMINI_HTTP_PROXY / GEMINI_HTTPS_PROXY).
    # SOCKS5: socks5://user:pass@host:port или socks5h://... (GEMINI_SOCKS5_PROXY);
    # для HTTPS через SOCKS нужен пакет PySocks.
    gemini_http_proxy: str
    gemini_https_proxy: str
    gemini_socks_proxy: str
    wolfram_app_id: str
    wolfram_timeout_s: float
    github_token: str
    github_model: str
    github_base_url: str
    github_temperature: float
    github_top_p: float
    github_max_tokens: int
    github_timeout_s: float
    github_retries: int
    response_max_tokens: int
    tesseract_ocr_lang: str
    use_local_ocr: bool
    request_timeout_s: float
    verify_ssl: bool
    ca_bundle: str
    ocr_top_crop_px: int
    max_ocr_chars: int
    max_answer_chars: int
    tts_rate: int
    use_tts: bool
    fallback_answer: str
    use_button_mode: bool
    # Ctrl-подсказка: show | hide | auto (auto — не показывать оверлей, если похоже запущен OBS/рекордер).
    peek_overlay_mode: str


@dataclass
class AppState:
    is_processing: bool = False
    tts_engine: Optional[pyttsx3.Engine] = None
    lock: threading.Lock = field(default_factory=threading.Lock)
    speak_lock: threading.Lock = field(default_factory=threading.Lock)
    answer_cache: dict[str, str] = field(default_factory=dict)
    bearer_token: str = ""
    token_expires_at: float = 0.0
    github_last_http_status: int = 0
    gemini_last_error: str = ""
    wolfram_last_error: str = ""
    # Последний ответ (для прозрачного окна по удержанию Ctrl)
    last_answer: str = ""
    # Кто вернул последний ответ (GitHub / Gemini / WA / кэш …); для Ctrl-подсказки и логов.
    last_answer_source: str = ""
    # Перед start_capture_thread(): "=" → multi, "-" → multi_mcq, Enter — single
    capture_mode_for_next_run: str = "single"


def env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def parse_peek_overlay_mode(value: str) -> str:
    """ASSISTANT_PEEK_OVERLAY: show | hide | auto."""
    v = (value or "auto").strip().lower()
    if v in ("0", "false", "no", "off", "hide", "hidden", "none"):
        return "hide"
    if v in ("1", "true", "yes", "on", "show", "visible", "always"):
        return "show"
    if v in ("auto", "streaming", "safe", "detect"):
        return "auto"
    return "auto"


def load_local_dotenv(path: str = ".env") -> None:
    """Простой .env loader без внешних зависимостей."""
    if not os.path.exists(path):
        return
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip("'\"")
                if key and key not in os.environ:
                    os.environ[key] = value
    except Exception:
        pass


def load_config() -> AppConfig:
    return AppConfig(
        ai_provider=(os.getenv("AI_PROVIDER", "github").strip().lower() or "github"),
        # Предпочтительный вариант: OAuth credentials в GIGACHAT_CREDENTIALS.
        # GIGACHAT_API_KEY оставлен как fallback (Bearer token).
        gigachat_api_key=os.getenv(
            "GIGACHAT_API_KEY",
            "MDE5ZDkxZDMtYTAxYS03NWIxLTk0OGEtZjM1YjM4MzQxMzkwOjdjYWRmNmFjLWIwNWUtNDc2Ni1hODQxLTZlMmM2ZDUxNDgwYw==",
        ).strip(),
        gigachat_credentials=os.getenv("GIGACHAT_CREDENTIALS", "").strip(),
        gigachat_scope=os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS").strip(),
        gigachat_auth_url=os.getenv("GIGACHAT_AUTH_URL", "https://ngw.devices.sberbank.ru:9443/api/v2/oauth").strip(),
        gigachat_model=os.getenv("GIGACHAT_MODEL", "GigaChat-2"),
        # Модель для скриншотов: базовая GigaChat-2 НЕ примет attachments. Пусто = GigaChat-2-Pro.
        gigachat_vision_model=os.getenv("GIGACHAT_VISION_MODEL", "").strip(),
        gigachat_base_url=os.getenv("GIGACHAT_BASE_URL", "https://gigachat.devices.sberbank.ru/api/v1").rstrip("/"),
        deepseek_api_key=os.getenv("DEEPSEEK_API_KEY", "").strip(),
        deepseek_model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat").strip() or "deepseek-chat",
        deepseek_base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/"),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        # Дефолт намеренно "хуже/дешевле", чтобы было больше доступных запросов.
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash",
        gemini_base_url=os.getenv("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta").rstrip("/"),
        gemini_timeout_s=float(os.getenv("GEMINI_TIMEOUT_S", "60")),
        gemini_retries=max(0, int(os.getenv("GEMINI_RETRIES", "1"))),
        gemini_retry_backoff_s=float(os.getenv("GEMINI_RETRY_BACKOFF_S", "1.5")),
        gemini_http_proxy=os.getenv("GEMINI_HTTP_PROXY", "").strip(),
        gemini_https_proxy=os.getenv("GEMINI_HTTPS_PROXY", "").strip(),
        gemini_socks_proxy=(
            os.getenv("GEMINI_SOCKS5_PROXY", "").strip()
            or os.getenv("GEMINI_SOCKS_PROXY", "").strip()
        ),
        wolfram_app_id=os.getenv("WOLFRAM_APP_ID", "").strip(),
        wolfram_timeout_s=float(os.getenv("WOLFRAM_TIMEOUT_S", "12")),
        github_token=os.getenv("GITHUB_TOKEN", "").strip(),
        github_model=os.getenv("GITHUB_MODEL", "openai/gpt-4.1").strip() or "openai/gpt-4.1",
        github_base_url=os.getenv("GITHUB_BASE_URL", "https://models.github.ai/inference").rstrip("/"),
        github_temperature=float(os.getenv("GITHUB_TEMPERATURE", "1")),
        github_top_p=float(os.getenv("GITHUB_TOP_P", "1")),
        github_max_tokens=max(1, int(os.getenv("GITHUB_MAX_TOKENS", "256"))),
        github_timeout_s=float(os.getenv("GITHUB_TIMEOUT_S", "25")),
        github_retries=max(0, int(os.getenv("GITHUB_RETRIES", "0"))),
        response_max_tokens=max(32, int(os.getenv("RESPONSE_MAX_TOKENS", "160"))),
        request_timeout_s=float(os.getenv("GIGACHAT_TIMEOUT_S", "20")),
        verify_ssl=env_bool("GIGACHAT_VERIFY_SSL", False),
        ca_bundle=os.getenv("GIGACHAT_CA_BUNDLE", "").strip(),
        # Языки Tesseract: +equ помогает со знаками √, степенями. Если equ не установлен, задайте rus+eng.
        tesseract_ocr_lang=os.getenv("TESSERACT_OCR_LANG", "rus+eng+equ").strip() or "rus+eng+equ",
        # 1 = старый режим: Tesseract -> текст -> GigaChat. 0 = скрин как файл в GigaChat (vision).
        use_local_ocr=env_bool("USE_LOCAL_OCR", False),
        ocr_top_crop_px=int(os.getenv("OCR_TOP_CROP_PX", "0")),
        max_ocr_chars=int(os.getenv("MAX_OCR_CHARS", "6000")),
        max_answer_chars=int(os.getenv("MAX_ANSWER_CHARS", "120")),
        tts_rate=int(os.getenv("TTS_RATE", "120")),
        use_tts=env_bool("USE_TTS", True),
        fallback_answer=os.getenv("DEFAULT_FALLBACK_ANSWER", "1").strip() or "1",
        use_button_mode=env_bool("USE_BUTTON_MODE", False),
        peek_overlay_mode=parse_peek_overlay_mode(os.getenv("ASSISTANT_PEEK_OVERLAY", "auto")),
    )


load_local_dotenv(
    path=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
)
CONFIG = load_config()
STATE = AppState()


def gemini_request_proxies() -> Optional[dict[str, str]]:
    """Прокси только для запросов Gemini. SOCKS5 имеет приоритет над HTTP(S)."""
    socks = (CONFIG.gemini_socks_proxy or "").strip()
    if socks:
        if "://" not in socks:
            socks = f"socks5://{socks}"
        return {"http": socks, "https": socks}
    if CONFIG.gemini_http_proxy or CONFIG.gemini_https_proxy:
        return {
            "http": CONFIG.gemini_http_proxy or CONFIG.gemini_https_proxy,
            "https": CONFIG.gemini_https_proxy or CONFIG.gemini_http_proxy,
        }
    return None


def gemini_socks_proxy_configured() -> bool:
    return bool((CONFIG.gemini_socks_proxy or "").strip())


def warn_gemini_socks_dependency() -> None:
    if not gemini_socks_proxy_configured():
        return
    try:
        importlib.import_module("socks")  # PySocks
    except ImportError:
        print(
            "⚠️ Задан GEMINI_SOCKS5_PROXY, но не установлен PySocks. "
            "Выполните: pip install PySocks"
        )


def normalize_capture_mode(mode: str) -> str:
    """single | multi (=) | multi_mcq (-, несколько вариантов ответа по условию)."""
    m = (mode or "").strip()
    if m in ("single", "multi", "multi_mcq"):
        return m
    return "single"


def response_max_tokens_for_mode(mode: str) -> int:
    m = normalize_capture_mode(mode)
    base = max(32, CONFIG.response_max_tokens)
    if m == "multi_mcq":
        # «Несколько верных»: нужно перечислить несколько длинных формулировок — запас по токенам.
        return min(768, max(base, 420))
    return base


def gemini_max_output_tokens(mode: str) -> int:
    m = normalize_capture_mode(mode)
    base = max(32, CONFIG.response_max_tokens)
    if m == "multi_mcq":
        return min(768, max(base, 420))
    return base


def github_models_max_tokens(mode: str) -> int:
    """Лимит completion для GitHub API; для «несколько верных» не режем ниже запроса к модели."""
    m = normalize_capture_mode(mode)
    req = response_max_tokens_for_mode(m)
    if m == "multi_mcq":
        return min(2048, max(CONFIG.github_max_tokens, req))
    return min(CONFIG.github_max_tokens, req)


if not CONFIG.verify_ssl:
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

LATIN_SPEAK = {
    "A": "эй", "B": "би", "C": "си", "D": "ди", "E": "и", "F": "эф", "G": "джи",
    "H": "эйч", "I": "ай", "J": "джей", "K": "кей", "L": "эл", "M": "эм", "N": "эн",
    "O": "оу", "P": "пи", "Q": "кью", "R": "ар", "S": "эс", "T": "ти", "U": "ю",
    "V": "ви", "W": "дабл-ю", "X": "икс", "Y": "уай", "Z": "зет",
}

DIGIT_SPEAK = {
    "0": "ноль", "1": "один", "2": "два", "3": "три", "4": "четыре",
    "5": "пять", "6": "шесть", "7": "семь", "8": "восемь", "9": "девять",
}

BAD_ANSWER_PATTERNS = [
    "необходима дополнительная информация",
    "недостаточно информации",
    "это вопрос",
    "не могу определить",
    "не могу ответить",
    "нужно больше данных",
    "уточните",
    "правильный вариант ответа",
]

SELECTED_MARKER_PATTERNS = [
    "вы выбрали",
    "выбранный вариант",
    "выбранный ответ",
    "отмеченный вариант",
    "правильный ответ выбран",
]

JUNK_UI_PATTERNS = [
    "avatar",
    "subbs",
    "подпис",
    "share",
    "like",
    "comment",
]


def compact_spaces(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip())


def is_bad_answer(value: str) -> bool:
    text = compact_spaces(value).lower()
    return (not text) or any(pat in text for pat in BAD_ANSWER_PATTERNS)


def strip_question_echo(value: str, mode: str = "single") -> str:
    text = compact_spaces(value)
    if not text:
        return text
    text = re.sub(r"(?i)^.*?(вопрос|условие|задача)\s*[:\-]\s*", "", text).strip()
    m = normalize_capture_mode(mode)
    if m == "multi_mcq":
        # Нельзя брать «хвост после последнего ?»: в задании есть «выберите все…?»,
        # а ответ — длинный список; эвристика давала обломки вроде «перевод ТЭС с у».
        return text
    if "?" in text and len(text) > 20:
        parts = [p.strip() for p in text.split("?") if p.strip()]
        if len(parts) >= 2 and len(parts[-1]) <= 100:
            return parts[-1]
    return text


def strip_selected_markers(value: str) -> str:
    """Убирает следы UI-выбора вариантов из OCR-текста."""
    text = (value or "")
    # Частые визуальные маркеры выбранного пункта в тестах.
    text = re.sub(r"[✓✔☑✅●◉◍◌⦿⬤■▪▣◆◇]", " ", text)
    text = re.sub(r"\(\s*[xххX]\s*\)", " ", text)
    text = re.sub(r"\[\s*[xххX]\s*\]", " ", text)
    text = re.sub(r"\bselected\b", " ", text, flags=re.IGNORECASE)
    # Частый OCR-мусор из интерфейса/иконок.
    text = re.sub(r"[©‹›«»©®™]", " ", text)
    text = compact_spaces(text)
    return text


def is_selected_ui_line(value: str) -> bool:
    line = compact_spaces(value).lower()
    if not line:
        return True
    return any(p in line for p in SELECTED_MARKER_PATTERNS)


def normalize_math_ocr(value: str) -> str:
    """Нормализация частых OCR-ошибок в формулах/вариантах (корни, степени, знаки)."""
    text = value or ""
    # Тире и знак минус; умножение и деление
    text = text.replace("—", "-").replace("–", "-").replace("−", "-")
    text = text.replace("×", "*").replace("·", "*").replace("∙", "*")
    text = text.replace("÷", "/")
    text = text.replace("≤", "<=").replace("≥", ">=").replace("≠", "!=")
    # Unicode-надстрочные ⁰…⁹, ⁺⁻ и совместимые ² ³ ¹
    _super = "⁰¹²³⁴⁵⁶⁷⁸⁹"
    for i, ch in enumerate(_super):
        text = text.replace(ch, f"^{i}")
    text = text.replace("⁺", "+").replace("⁻", "-").replace("⁼", "=")
    text = text.replace("⁽", "(").replace("⁾", ")")
    text = text.replace("ⁿ", "^n").replace("ˣ", "^x")
    text = text.replace("²", "^2").replace("³", "^3").replace("¹", "^1")
    # Подстрочные ₀…₉
    for i in range(10):
        text = text.replace(chr(0x2080 + i), f"_{i}")
    # Полноширинные латинские (шрифты/подстановки) → обычные, иначе эвристика V не сработает
    text = text.replace("\uFF36", "V").replace("\uFF56", "v")
    # Tesseract нередко читает «√» как V или v, если equ не подхватился или мелкий штрих
    for _r in ("V", "v"):
        text = re.sub(
            rf"(?<![A-Za-zА-Яа-яЁё]){re.escape(_r)}\s*\(",
            "√(",
            text,
        )
        text = re.sub(
            rf"(?<![A-Za-zА-Яа-яЁё]){re.escape(_r)}\s*(\d+)",
            r"√\1",
            text,
        )
    # Словесная форма корня из OCR: "16 корня 3" -> "16*sqrt(3)", "корень 5" -> "sqrt(5)"
    text = re.sub(
        r"(?i)\b(\d+|[A-Za-zА-Яа-яЁё])\s*кор(?:ень|ня)\s*(\d+|[A-Za-zА-Яа-яЁё]|\([^)]*\))",
        r"\1*sqrt(\2)",
        text,
    )
    text = re.sub(
        r"(?i)\bкор(?:ень|ня)\s*(\d+|[A-Za-zА-Яа-яЁё]|\([^)]*\))",
        r"sqrt(\1)",
        text,
    )
    # Корни: сначала кубический, потом квадратный
    text = re.sub(r"∛\s*\(", "cbrt(", text)
    text = re.sub(r"∛\s*(\d+)", r"cbrt(\1)", text)
    text = re.sub(r"∛\s*([A-Za-zа-яА-ЯхХ])", r"cbrt(\1)", text, flags=0)
    text = re.sub(r"∛", "cbrt", text)
    text = re.sub(r"∜\s*\(", "root4(", text)
    text = re.sub(r"√\s*\(", "sqrt(", text)
    text = re.sub(r"√\s*(\d+)", r"sqrt(\1)", text)
    text = re.sub(r"√\s*([A-Za-zа-яА-ЯхХ])", r"sqrt(\1)", text, flags=0)
    text = re.sub(r"√\s*(\()", r"sqrt\1", text)
    text = re.sub(r"√", "sqrt ", text)
    # Пробелы вокруг степени: "x ^ 2" -> "x^2"
    text = re.sub(r"(\S)\s*\^\s*(\d+)", r"\1^\2", text)
    text = re.sub(r"(\S)\s*\^\s*\(", r"\1^(", text)
    # Часто OCR путает латинскую x с кириллической х.
    text = re.sub(r"(?i)\b[хx]\s*\^\s*2\b", "x^2", text)
    text = re.sub(r"(?i)\b[хx]\s*2\b", "x^2", text)
    text = re.sub(r"(?i)\b[хx]\s*-\s*1\b", "x - 1", text)
    text = re.sub(r"(?i)\bx\s*\^\s*(\d+)", r"x^\1", text)
    # Не трогать <=, >=, != — только одиночные + - * / =
    text = re.sub(r"\s*([+\-*/=])\s*", r" \1 ", text)
    text = re.sub(r"<\s*=", "<=", text)
    text = re.sub(r">\s*=", ">=", text)
    text = re.sub(r"!\s*=", "!=", text)
    return compact_spaces(text)


def is_junk_ui_line(value: str) -> bool:
    line = compact_spaces(value).lower()
    if not line:
        return True
    if any(p in line for p in JUNK_UI_PATTERNS):
        return True
    # Линии без букв/цифр почти всегда OCR-мусор.
    if not re.search(r"[A-Za-zА-Яа-я0-9]", line):
        return True
    return False


def _format_multi_mcq_numbers_only(text: str, has_math_markers: bool) -> str:
    """Режим '-': привести ответ к виду «1, 2, 4», если модель уже вывела только номера."""
    if has_math_markers:
        return text
    s = compact_spaces(text.replace(";", ","))
    s = re.sub(r"(?i)\s+и\s+", ", ", s)
    s = re.sub(r"\s*,\s*", ", ", s)
    # Только цифры и запятые (возможны хвостовые знаки)
    core = s.strip().rstrip(".,)")
    if not re.fullmatch(r"\d{1,2}(?:\s*,\s*\d{1,2})+", core):
        return text
    parts = [p.strip() for p in core.split(",") if p.strip()]
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        if not re.fullmatch(r"\d{1,2}", p):
            return text
        n = int(p)
        if n < 1 or n > 30:
            return text
        if p not in seen:
            seen.add(p)
            out.append(str(n))
    return ", ".join(out) if len(out) >= 2 else text


def normalize_answer(raw: str, fallback: str, mode: str = "single") -> str:
    text = compact_spaces(raw)
    if not text:
        return fallback

    m = normalize_capture_mode(mode)

    text = re.sub(r"[*_`>#]+", " ", text)
    text = re.sub(r"(?i)\b(ответ|answer)\s*[:\-]\s*", "", text)
    text = strip_question_echo(compact_spaces(text), m)
    # Одно предложение — для математики/коротких ответов; для «несколько верных» режет списки и фразы с «ТЭС.» и т.п.
    if m != "multi_mcq":
        text = re.split(r"(?<!\d)[.!?]\s+", text, maxsplit=1)[0].strip() or text

    letters = re.findall(r"\b([A-EА-Е])\b", text.upper())
    digits = re.findall(r"\b([1-9])\b", text)
    # В тестах полезно схлопывать "A и C" -> "A, C" и "2 и 4" -> "2, 4".
    # Но для математики (x=2, sqrt(3), 1/2, sin(...) и т.д.) это ломает корректный ответ,
    # поэтому делаем это только для "чистых" ответов-списков вариантов.
    has_math_markers = bool(
        re.search(r"[=+\-*/^()√π]|sqrt|sin|cos|tan|ctg|tg|cot|log|ln|x|y|z", text, flags=re.IGNORECASE)
    )
    if len(text) <= 40 and not has_math_markers:
        if letters and re.fullmatch(r"(?i)\s*[A-EА-Е](?:\s*[,;и/&]\s*[A-EА-Е])*\s*", text):
            text = ", ".join(dict.fromkeys(letters))
        elif digits and re.fullmatch(r"\s*[1-9](?:\s*[,;и/&]\s*[1-9])*\s*", text):
            text = ", ".join(dict.fromkeys(digits))

    text = strip_selected_markers(text)
    if m == "multi_mcq":
        text = _format_multi_mcq_numbers_only(text, has_math_markers)
    cap = CONFIG.max_answer_chars
    if m == "multi_mcq":
        cap = min(1400, max(cap * 6, 360))
    text = compact_spaces(text)[:cap]
    return fallback if is_bad_answer(text) else (text or fallback)


def tts_friendly_text(value: str) -> str:
    text = compact_spaces(value)
    if not text:
        return CONFIG.fallback_answer
    if len(text) <= 8 and re.fullmatch(r"[A-Za-z0-9\-_]+", text):
        spoken = []
        for ch in text:
            up = ch.upper()
            if up in LATIN_SPEAK:
                spoken.append(LATIN_SPEAK[up])
            elif ch in DIGIT_SPEAK:
                spoken.append(DIGIT_SPEAK[ch])
            elif ch in "-_":
                spoken.append(" ")
            else:
                spoken.append(ch)
        return compact_spaces(" ".join(spoken)) or CONFIG.fallback_answer
    return text


def get_tts_engine() -> pyttsx3.Engine:
    if STATE.tts_engine is None:
        STATE.tts_engine = pyttsx3.init()
        STATE.tts_engine.setProperty("rate", CONFIG.tts_rate)
    return STATE.tts_engine


def _speak_macos_say(text: str) -> bool:
    """Системная озвучка macOS — стабильно работает из фоновых потоков."""
    wpm = max(120, min(380, int(CONFIG.tts_rate * 1.6)))
    result = subprocess.run(
        ["say", "-r", str(wpm), text],
        capture_output=True,
        text=True,
        timeout=120,
    )
    return result.returncode == 0


def _speak_pyttsx3(text: str) -> None:
    engine = get_tts_engine()
    stop = getattr(engine, "stop", None)
    if callable(stop):
        try:
            stop()
        except Exception:
            pass
    engine.say(text)
    engine.runAndWait()


def speak_answer(answer: str) -> None:
    if not CONFIG.use_tts:
        return
    text = tts_friendly_text(answer) if answer else CONFIG.fallback_answer
    text = compact_spaces(text) or CONFIG.fallback_answer

    with STATE.speak_lock:
        errors: list[str] = []

        if platform.system() == "Darwin":
            try:
                if _speak_macos_say(text):
                    return
                errors.append("say вернул ненулевой код")
            except Exception as error:
                errors.append(f"say: {error}")

        try:
            _speak_pyttsx3(text)
            return
        except Exception as error:
            errors.append(f"pyttsx3: {error}")

        if platform.system() == "Darwin":
            try:
                subprocess.run(["say", text], timeout=120, check=False)
                return
            except Exception as error:
                errors.append(f"say fallback: {error}")

        print("⚠️ Озвучка не удалась:", "; ".join(errors))


def create_temp_png() -> str:
    with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as tmp:
        return tmp.name


def capture_screen_to_file() -> str:
    path = create_temp_png()
    screenshot = pyautogui.screenshot()
    screenshot.save(path)
    return path


def _tesseract_ocr_languages() -> list[str]:
    """Цепочка: пользователь → rus+eng+equ → eng+equ (корни/формулы) → rus+eng → eng."""
    out: list[str] = []
    seen: set[str] = set()
    for part in (
        (CONFIG.tesseract_ocr_lang or "").strip(),
        "rus+eng+equ",
        "eng+equ",
        "rus+eng",
        "eng",
    ):
        if part and part not in seen:
            seen.add(part)
            out.append(part)
    return out


def tesseract_image_to_string(pytesseract, img, psm: int) -> str:
    """OCR с Tesseract; --oem 1. equ (если установлен) даёт «√» и иные формульные знаки лучше rus+eng."""
    oem = "--oem 1"
    cfg = f"--psm {psm} {oem}"
    for lang in _tesseract_ocr_languages():
        try:
            s = (pytesseract.image_to_string(img, lang=lang, config=cfg) or "").strip()
        except Exception:
            continue
        if s:
            return s
    return ""


def extract_text_local_ocr(image_path: str) -> str:
    try:
        pytesseract = importlib.import_module("pytesseract")
        pil_image = importlib.import_module("PIL.Image")
        pil_ops = importlib.import_module("PIL.ImageOps")
        pil_enhance = importlib.import_module("PIL.ImageEnhance")
    except Exception:
        return ""

    try:
        def prep(img, upscale: float = 1.0, binarize: bool = False):
            img = pil_ops.exif_transpose(img).convert("L")
            img = pil_ops.autocontrast(img)
            img = pil_enhance.Contrast(img).enhance(1.7)
            if binarize:
                # Тонкие штрихи у «√» с фоном сливаются; порог по гистограмме оставляет чёткий контур
                hist = img.histogram()
                t = 175
                if len(hist) == 256:
                    total = sum(hist) or 1
                    c = 0
                    for i, n in enumerate(hist):
                        c += n
                        if c * 2 >= total:
                            t = max(120, min(210, int(i * 0.85)))
                            break
                img = img.point(lambda p, th=t: 255 if p > th else 0, mode="1").convert("L")
            if upscale > 1:
                img = img.resize((int(img.width * upscale), int(img.height * upscale)))
            return img

        def run_ocr(img, psm: int) -> str:
            return tesseract_image_to_string(pytesseract, img, psm)

        image = pil_image.open(image_path)
        w, h = image.size
        # Читаем весь экран, но отсекаем верхнюю часть (панель браузера/адресная строка).
        top = max(0, min(CONFIG.ocr_top_crop_px, h - 1))
        image = image.crop((0, top, w, h))
        w, h = image.size

        # Несколько проходов + отдельный проход по нижней части, где часто варианты ответа.
        full_a = run_ocr(prep(image, upscale=1.0), psm=6)
        full_b = run_ocr(prep(image, upscale=1.4), psm=4)
        full_c = run_ocr(prep(image, upscale=1.8), psm=11)

        bottom_crop = image.crop((0, int(h * 0.45), w, h))
        bottom_a = run_ocr(prep(bottom_crop, upscale=2.0), psm=6)
        bottom_b = run_ocr(prep(bottom_crop, upscale=2.2), psm=11)
        bottom_c = run_ocr(prep(bottom_crop, upscale=2.2, binarize=True), psm=6)

        blocks = [full_a, full_b, full_c, bottom_a, bottom_b, bottom_c]
        merged_lines = []
        seen = set()
        for block in blocks:
            if not block:
                continue
            for line in block.splitlines():
                line_clean = strip_selected_markers(line.strip())
                line_clean = normalize_math_ocr(line_clean)
                if is_selected_ui_line(line_clean) or is_junk_ui_line(line_clean):
                    continue
                key = compact_spaces(line_clean).lower()
                if len(key) < 2 or key in seen:
                    continue
                seen.add(key)
                merged_lines.append(line_clean)

        text = "\n".join(merged_lines).strip()
        if not text:
            text = max(blocks, key=len, default="")

        text = normalize_math_ocr(text)
        return text[: CONFIG.max_ocr_chars]
    except Exception:
        return ""


def text_cache_key(text: str, mode: str = "single") -> str:
    m = normalize_capture_mode(mode)
    payload = f"{m}::{compact_spaces(text).lower()}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# Триггеры: геометрия / чертёж / схема (в OCR-режиме подмешиваем vision по тому же скрину)
_GEOMETRY_OCR = re.compile(
    r"(?i)"
    r"геометр\w*|планимет\w*|стереомет\w*|"
    r"треуголь\w*|четыр(ё|е)хуг\w*|4[\s\-]хуг\w*|"
    r"параллел\w*|трапец\w*|"
    r"круг\w*|окружн\w*|"
    r"радиус\w*|диам\w*|"
    r"цилиндр\w*|конус\w*|сфер\w*|\bшар\w*|"
    r"призм\w*|многогран\w*|"
    r"куб\w*|прямоуг\w*|ромб\w*|"
    r"медиан\w*|биссект\w*|катет\w*|гипотенуз\w*|"
    r"вписан\w*|описан\w*|"
    r"сектор\w*|дуг\w*|хорд\w*|касатель\w*|"
    r"подоб(ие|ия|и)\b|"
    r"площад\w*|об[ъь][её]м\w*|периметр\w*|"
    r"черт[её]ж\w*|рисунк\w*|на\s+рис(ун(ке|а|ку)?)?|"
    r"схем\w*|граф(ик\w*)?|"
    r"\bрис\."
)


def looks_like_geometry_task(text: str) -> bool:
    """Стоит ли для задачи смотреть и на скрин, а не только на OCR-текст."""
    if not (text or "").strip():
        return False
    if re.search(r"[∠°]|\bπ\b", text or ""):
        return True
    return bool(_GEOMETRY_OCR.search(text or ""))


def get_gigachat_bearer_token() -> str:
    now = time.time()
    if STATE.bearer_token and now < STATE.token_expires_at - 30:
        return STATE.bearer_token

    # Fallback: if user passed direct bearer token.
    if CONFIG.gigachat_api_key and not CONFIG.gigachat_credentials:
        STATE.bearer_token = CONFIG.gigachat_api_key
        STATE.token_expires_at = now + 600
        return STATE.bearer_token

    if not CONFIG.gigachat_credentials:
        raise RuntimeError("Не задан GIGACHAT_CREDENTIALS или GIGACHAT_API_KEY.")

    return request_oauth_token(CONFIG.gigachat_credentials)


def request_oauth_token(credentials: str) -> str:
    now = time.time()
    if not credentials:
        raise RuntimeError("Пустые credentials для OAuth.")

    verify_arg: object = CONFIG.verify_ssl
    if CONFIG.ca_bundle:
        verify_arg = CONFIG.ca_bundle

    headers = {
        "Authorization": f"Basic {credentials}",
        "RqUID": str(uuid.uuid4()),
        "Content-Type": "application/x-www-form-urlencoded",
    }
    data = {"scope": CONFIG.gigachat_scope}

    response = requests.post(
        CONFIG.gigachat_auth_url,
        headers=headers,
        data=data,
        timeout=CONFIG.request_timeout_s,
        verify=verify_arg,
    )
    response.raise_for_status()
    body = response.json()

    token = (body.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("GigaChat auth вернул пустой access_token.")

    expires_at_ms = body.get("expires_at")
    if isinstance(expires_at_ms, (int, float)):
        STATE.token_expires_at = float(expires_at_ms) / 1000.0
    else:
        STATE.token_expires_at = now + 1800

    STATE.bearer_token = token
    return token


def gigachat_headers() -> dict:
    token = get_gigachat_bearer_token()
    return {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }


def gigachat_verify_arg() -> object:
    if CONFIG.ca_bundle:
        return CONFIG.ca_bundle
    return CONFIG.verify_ssl


def shared_system_content() -> str:
    return (
        "Ты — эксперт по решению тестов по всем школьным и академическим дисциплинам. "
        "Твоя задача — давать максимально точный и краткий ответ. "
        "Правила оформления ответа: выводи только финальный ответ. "
        "Никаких объяснений, шагов решения, вводных фраз и повторов условия. "
        "Если нужен один ответ — пиши только букву (A, B...) или цифру. "
        "Если ответов несколько — перечисли их через запятую в одну строку. "
        "Логика решения: если видишь квадратные чекбоксы или фразы «выберите все», «укажите верные» — ищи все "
        "подходящие варианты. Если кружки или «выберите один» — давай строго один. "
        "Геометрия: сначала определи, что именно требуется найти в вопросе (угол, длину, площадь, периметр, "
        "радиус, диаметр, гипотенузу, отношение и т.п.), и решай именно эту цель, а не соседнюю величину. "
        "Отвечай строго тем объектом, который запрошен. Примеры: если спросили «найдите угол A» — верни только "
        "значение угла A; если спросили «найдите площадь треугольника» — верни площадь, а не сторону; "
        "если спросили «выберите верные утверждения» — верни номера/буквы утверждений, а не число. "
        "Математика: при наличии тригонометрии, корней или степеней выполни вычисления трижды во внутреннем "
        "монологе перед выводом результата. "
        "Общеобразовательные предметы: игнорируй любые пометки «уже выбрано» или «галочка» в тексте. "
        "Выбирай ответ на основе знаний, а не чужого выбора. "
        "Решительность: никогда не пиши, что данных недостаточно. "
        "Выбирай наиболее логичный и обоснованный вариант из предложенных."
    )


def gigachat_system_content() -> str:
    """Backward-compatible alias: промпт общий для всех провайдеров."""
    return shared_system_content()


def gigachat_mode_suffix(mode: str) -> str:
    """Смещение смысла по клавише: = / - / Enter."""
    m = normalize_capture_mode(mode)
    if m == "multi_mcq":
        return (
            " Доп. указание: пользователь нажал **клавишу - (минус)** — режим **несколько верных ответов** "
            "(минимум два). Ответ **только номерами пунктов**: посчитай варианты **сверху вниз** первым строкам списка "
            "(исключая заголовок и номер задания на платформе) присвой 1, 2, 3… Выведи **только** цифры через запятую "
            "и пробел, например: 1, 2, 4 — без текста формулировок, без букв, без точек в конце."
        )
    if m == "multi":
        return (
            " Доп. указание: пользователь нажал **клавишу =** — режим **общеобразовательных** заданий "
            "(информатика, русский, история, литература, география, обществознание, физика, химия и т.д.). "
            "Работай как универсальный тестовый ассистент для НЕ-математических вопросов; "
            "если уместен множественный ответ — перечисли все варианты в одной строке."
        )
    return (
        " Доп. указание: пользователь нажал **Enter** — режим **только математика** "
        "(арифметика, алгебра, геометрия, уравнения, проценты, формулы, вычисления). "
        "Сконцентрируйся на математическом решении и проверке; для нематематических задач не расширяй рассуждение, "
        "а всё равно верни максимально вероятный короткий ответ."
    )


def gigachat_vision_user_prompt(mode: str = "single") -> str:
    m = normalize_capture_mode(mode)
    if m == "multi_mcq":
        return (
            "На изображении — задание с **несколькими верными** из списка (чекбоксы / «выберите все верные»). "
            "Посчитай строки вариантов **сверху вниз**: первый пункт списка = **1**, следующий = **2**, и т.д. "
            "**Не путай** с номером задания на странице (например «Задание 6»). "
            "Ответ — **только номера всех верных пунктов** через запятую и пробел в одной строке, например: 1, 3, 6. "
            "Запрещено писать текст формулировок, пояснения и номера задания/урока — только цифры пунктов."
        )
    base = (
        "На изображении — скриншот с тестовым заданием (в т.ч. общеобразовательные предметы: информатика, география, "
        "русский, химия, физика, история, литература, обществознание и Математика и т.д.). "
        "Реши задание по тому, что видно на картинке. "
        "Если в кадре **чертёж, схема, геометрическая фигура, график** — ориентируйся на **рисунок** (углы, подписи, "
        "знаки, соотношения); по **геометрии** текст на скрине может совпадать с подписями на схеме не идеально. "
        "Верни только финальный ответ в одной короткой строке, без пересказа условия. "
        "Игнорируй маркер «выбрано пользователем» у вариантов. "
        "Помни: **не всегда** допустим **один** ответ — в школьных тестах часто встречается **несколько** правильных. "
        "Если у пунктов **квадратные** значки/чекбоксы (а не круги), а по тексту видно, что выбирают **все**, что "
        "подходят — укажи **все** соответствующие буквы/номера в одной строке через запятую. "
        "Если по виду/условию это **один** ответ (часто круглые кружки у вариантов) — дай **один** вариант. "
        "Не пиши, что данных мало: выбери наиболее обоснованный вариант или набор вариантов. "
        "Реши следующую задачу по математике и предоставь только финальный ответ. "
        "Не включай в ответ: объяснения, шаги решения, теоретические справки, дополнительные комментарии. "
        "Просто дай итоговый ответ. "
        "Крайне важно: если в задаче есть тригонометрические функции (синус, косинус, тангенс, котангенс), "
        "корни или степени, обязательно перепроверь результат минимум дважды (предпочтительно трижды) и "
        "убедись в точности вычислений."
    )
    if m == "multi":
        return base + " Пользователь выбрал режим **=**: при сомнении **предпочитай** перечислить **все** уместные варианты."
    return base + " Пользователь нажал **Enter**: **один** итоговый вариант, если вопрос к одиночному выбору/одному ответу."


def gigachat_model_for_vision() -> str:
    """GigaChat-2 без «vision»: 422 Model does not support image — нужен Pro/Max и т.п."""
    v = (CONFIG.gigachat_vision_model or "").strip()
    if v:
        return v
    return "GigaChat-2-Pro"


def gigachat_payload(task_text: str, mode: str = "single") -> dict:
    m = normalize_capture_mode(mode)
    system = shared_system_content() + gigachat_mode_suffix(m)
    return {
        "model": CONFIG.gigachat_model,
        "temperature": 0,
        "max_tokens": response_max_tokens_for_mode(m),
        "stream": False,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": f"Текст задания:\n{task_text}"},
        ],
    }


def gigachat_payload_with_image(file_id: str, mode: str = "single") -> dict:
    m = normalize_capture_mode(mode)
    system = shared_system_content() + gigachat_mode_suffix(m)
    return {
        "model": gigachat_model_for_vision(),
        "temperature": 0,
        "max_tokens": response_max_tokens_for_mode(m),
        "stream": False,
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": gigachat_vision_user_prompt(m),
                "attachments": [file_id],
            },
        ],
    }


def gigachat_geometry_ocr_hybrid_user_prompt(ocr_text: str, mode: str) -> str:
    """Текст задания из OCR + тот же кадр картинкой (для геометрии/чертжей)."""
    m = normalize_capture_mode(mode)
    lead = (
        "Ниже — текст, распознанный OCR со скрина; **к этому же сообщению прикреплён полный скриншот**. "
        "Для **геометрии, чертежей и схем** одного текста мало: **смотри рисунок** (углы, дуги, подписи к вершинам, "
        "отрезки, вспомогательные линии, отметки). Сопоставь OCR с тем, что видно на схеме; при расхождении доверяй **картинке**."
    )
    if m == "multi_mcq":
        lead += (
            " Пользователь нажал **-**: верных **несколько** — ответ **только номера пунктов** (1, 2, 4…) через запятую, "
            "считая строки вариантов сверху вниз; без текста формулировок."
        )
    elif m == "multi":
        lead += " Пользователь нажал **=**: при сомнении перечисли **все** уместные варианты в одной строке."
    else:
        lead += " Пользователь нажал **Enter**: **один** итоговый вариант, если вопрос не к множественному выбору."
    return f"{lead}\n\n--- Текст (OCR) ---\n{ocr_text}\n"


def gigachat_payload_with_image_and_ocr(ocr_text: str, file_id: str, mode: str) -> dict:
    m = normalize_capture_mode(mode)
    system = (
        shared_system_content()
        + gigachat_mode_suffix(m)
        + " К заданию есть **и OCR-текст, и прикреплённое изображение** — для чертежей и фигур учитывай **рисунок**."
    )
    return {
        "model": gigachat_model_for_vision(),
        "temperature": 0,
        "max_tokens": response_max_tokens_for_mode(m),
        "stream": False,
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": gigachat_geometry_ocr_hybrid_user_prompt(ocr_text, m),
                "attachments": [file_id],
            },
        ],
    }


def extract_openai_message_content(content: object) -> str:
    """
    Текст из OpenAI-совместимого message.content.
    Claude / часть прокси отдаёт content как список блоков, а не строку.
    """
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str) and block.strip():
                parts.append(block.strip())
                continue
            if not isinstance(block, dict):
                continue
            btype = (block.get("type") or "").lower()
            if btype in ("thinking", "redacted_thinking"):
                continue
            if btype in ("text", "output_text", ""):
                t = block.get("text")
                if isinstance(t, str) and t.strip():
                    parts.append(t.strip())
        return "\n".join(parts).strip()
    return ""


def parse_gigachat_answer(data: dict) -> str:
    if not isinstance(data, dict):
        return ""
    choices = data.get("choices") or []
    if not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    msg = first.get("message")
    if isinstance(msg, dict):
        return extract_openai_message_content(msg.get("content"))
    return ""


def using_deepseek() -> bool:
    return (CONFIG.ai_provider or "").strip().lower() == "deepseek"


def using_gemini() -> bool:
    return (CONFIG.ai_provider or "").strip().lower() == "gemini"


def using_github_models() -> bool:
    return (CONFIG.ai_provider or "").strip().lower() == "github"


def using_text_only_provider() -> bool:
    return using_deepseek()


def provider_name() -> str:
    if using_github_models():
        return "GitHub Models"
    if using_gemini():
        return "Gemini"
    if using_deepseek():
        return "DeepSeek"
    return "GigaChat"


def current_model_name() -> str:
    if using_github_models():
        return CONFIG.github_model
    if using_gemini():
        return CONFIG.gemini_model
    if using_deepseek():
        return CONFIG.deepseek_model
    return CONFIG.gigachat_model


def model_label_for(provider: str) -> str:
    p = (provider or "").strip().lower()
    if p == "gemini":
        return f"Gemini ({CONFIG.gemini_model})"
    if p == "github":
        return f"GitHub Models ({CONFIG.github_model})"
    if p == "deepseek":
        return f"DeepSeek ({CONFIG.deepseek_model})"
    return f"GigaChat ({CONFIG.gigachat_model})"


def deepseek_payload(task_text: str, mode: str = "single") -> dict:
    m = normalize_capture_mode(mode)
    system = shared_system_content() + gigachat_mode_suffix(m)
    return {
        "model": CONFIG.deepseek_model,
        "temperature": 0,
        "max_tokens": response_max_tokens_for_mode(m),
        "stream": False,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": f"Текст задания:\n{task_text}"},
        ],
    }


def deepseek_send_chat_completions(payload: dict) -> str:
    """OpenAI-compatible /chat/completions for DeepSeek."""
    url = f"{CONFIG.deepseek_base_url}/chat/completions"
    try:
        response = requests.post(
            url,
            json=payload,
            headers={
                "Authorization": f"Bearer {CONFIG.deepseek_api_key}",
                "Content-Type": "application/json",
            },
            timeout=CONFIG.request_timeout_s,
            verify=gigachat_verify_arg(),
        )
        response.raise_for_status()
        return parse_gigachat_answer(response.json())
    except requests.exceptions.HTTPError as error:
        status = getattr(error.response, "status_code", None)
        if status == 402:
            print("⚠️ DeepSeek: недостаточно баланса (402 Payment Required).")
        else:
            print(f"⚠️ Ошибка запроса DeepSeek: {error}")
        try:
            resp = getattr(error, "response", None)
            if resp is not None and resp.text:
                print(f"   {resp.text[:500]}")
        except Exception:
            pass
        return ""
    except requests.exceptions.RequestException as error:
        print(f"⚠️ Ошибка запроса DeepSeek: {error}")
        try:
            resp = getattr(error, "response", None)
            if resp is not None and resp.text:
                print(f"   {resp.text[:500]}")
        except Exception:
            pass
        return ""


def gemini_payload(task_text: str, mode: str = "single") -> dict:
    m = normalize_capture_mode(mode)
    system = shared_system_content() + gigachat_mode_suffix(m)
    return {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": f"Текст задания:\n{task_text}"}]}],
        "generationConfig": {"temperature": 0, "maxOutputTokens": gemini_max_output_tokens(m)},
    }


def gemini_vision_payload(image_path: str, mode: str = "single") -> dict:
    m = normalize_capture_mode(mode)
    system = shared_system_content() + gigachat_mode_suffix(m)
    mime = mimetypes.guess_type(image_path)[0] or "image/png"
    with open(image_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    return {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": gigachat_vision_user_prompt(m)},
                    {"inline_data": {"mime_type": mime, "data": b64}},
                ],
            }
        ],
        "generationConfig": {"temperature": 0, "maxOutputTokens": gemini_max_output_tokens(m)},
    }


def parse_gemini_answer(data: dict) -> str:
    cands = data.get("candidates") or []
    if not cands:
        return ""
    content = (cands[0] or {}).get("content") or {}
    parts = content.get("parts") or []
    out: list[str] = []
    for p in parts:
        t = p.get("text")
        if isinstance(t, str) and t.strip():
            out.append(t.strip())
    return compact_spaces(" ".join(out))


def is_math_like_text(value: str) -> bool:
    text = compact_spaces(value)
    if not text:
        return False
    return bool(
        re.search(
            r"[=+\-*/^()√π]|sqrt|sin|cos|tan|ctg|tg|cot|log|ln|integral|derivative|уравн|решите|вычисл|найдите",
            text,
            flags=re.IGNORECASE,
        )
    )


def is_unhelpful_wolfram_answer(value: str) -> bool:
    t_orig = compact_spaces(value)
    t = t_orig.lower()
    if not t:
        return True
    if "did not understand your input" in t or "no spoken result available" in t:
        return True
    if "reciprocal" in t:
        return True
    # Пересказ условия русским (WA часто отдаёт это из Input interpretation / описание задачи).
    cyr = len(re.findall(r"[а-яА-ЯёЁ]", t_orig))
    if cyr >= 10 and len(t_orig) > 35:
        return True
    if cyr >= 6 and re.search(
        r"(треугольник|найдите|вычислите|решите|сторон|угол|прямоугольн)", t
    ):
        return True
    # Часто WA вернёт переформулировку условия вида sin(...)=..., это не финальный ответ для школьных задач.
    if re.search(r"\b(sin|cos|tan|cot)\b\s*\(", t):
        return True
    # Отфильтровываем "интерпретацию" условия вместо финального числа/решения.
    if re.search(r"(sin|cos|tan|cot)\s*\(", t) and re.search(r"\b(ab|bc|ac)\b", t):
        return True
    return False


def _wolfram_plaintext_quality(text: str) -> int:
    """Выше — лучше: короткий числовой ответ предпочтительнее длинных формул."""
    if not text or is_unhelpful_wolfram_answer(text):
        return -10_000
    s = compact_spaces(text)
    # Чистое число / дробь / десятичная запись
    if re.fullmatch(r"[−\-]?\d+(?:[.,]\d+)?(?:\s*/\s*[−\-]?\d+(?:[.,]\d+)?)?", s):
        return 5000
    if len(s) <= 18 and re.search(r"\d", s) and len(re.findall(r"[а-яА-ЯёЁ]", s)) <= 2:
        return 3500
    if len(s) <= 48 and re.search(r"\d", s):
        return 1500 - len(s)
    return max(0, 800 - len(s))


def _wolfram_pod_title_rank(title: str) -> int:
    t = compact_spaces(str(title or "")).lower()
    penalty = (
        "input interpretation",
        "input ",
        "definition",
        "basic definition",
        "interactive",
        "plots",
        "plot ",
        "graph ",
        "visual ",
        "geometry",
        "diagram",
        "step-by",
        "possible intermediate",
        "alternate form",
    )
    for p in penalty:
        if p in t:
            return -800
    bonus = (
        "decimal approximation",
        "numerical",
        "numeric",
        "exact result",
        "result",
        "solution",
        "values",
        "value",
        "answer",
        "length",
        "area",
        "volume",
    )
    for b in bonus:
        if b in t:
            return 400
    return 0


def _maybe_fix_trig_den_vs_known_side(
    trig: str, angle: str, n_s: str, d_s: str, known_side: str, known_val: str
) -> tuple[str, str] | None:
    """Эвристика OCR: знаменатель sin часто ошибочно равен длине известной стороны."""
    if trig != "SIN":
        return None
    n = n_s.replace(",", ".")
    d = d_s.replace(",", ".")
    kv = known_val.replace(",", ".")
    if not (n.replace(".", "", 1).isdigit() and d.replace(".", "", 1).isdigit() and kv.replace(".", "", 1).isdigit()):
        return None

    ratio_map = {
        ("SIN", "A"): ("BC", "AB"),
        ("SIN", "B"): ("AC", "AB"),
    }
    pair = ratio_map.get((trig, angle))
    if not pair:
        return None
    opp, hyp = pair

    # Если подставились значения сторон вместо чисел дроби — не трогаем здесь.
    if known_side not in (opp, hyp):
        return None

    if float(d) != float(kv):
        return None

    den_candidates: list[str] = []
    try:
        nv_f = float(n)
        kv_f = float(kv)
        # Если числитель случайно совпал со стороной, попробуем обратную дробь (редкий OCR-сдвиг).
        if abs(nv_f - kv_f) < 1e-9:
            den_candidates.append(str(int(kv_f)))
    except ValueError:
        pass

    den_candidates.extend(["11", "11.", "11.0"])

    best_d = ""
    best_abs_err = 1e18
    for cand in den_candidates:
        try:
            dv = float(cand)
            if dv <= 0:
                continue
            est_ab = (float(kv) * dv) / float(n)
            err = abs(est_ab - round(est_ab))
            if err < best_abs_err:
                best_abs_err = err
                best_d = cand
        except ValueError:
            continue

    if best_d:
        return (n, best_d)
    return None


_CYR_VERTEX_UPPER_TO_LAT = str.maketrans({"А": "A", "В": "B", "С": "C"})


def _latinize_triangle_vertex_tokens(text: str) -> str:
    """Только вершины △ABC (AB, BC, sin A, …). Полный translate ломает русские слова (РАВЕН→РABЕН, В треугольнике→B …)."""
    s = re.sub(r"\b([ABCАВС]{2})\b", lambda m: m.group(1).translate(_CYR_VERTEX_UPPER_TO_LAT), text)
    s = re.sub(
        r"\b(SIN|COS|TAN|COT)\s*\(?\s*([ABCАВС])\s*\)?",
        lambda m: f"{m.group(1)}({m.group(2).translate(_CYR_VERTEX_UPPER_TO_LAT)})",
        s,
        flags=re.IGNORECASE,
    )
    return s


def prepare_wolfram_query(task_text: str) -> str:
    raw = (task_text or "").strip()
    if not raw:
        return ""

    # Спец-кейс для задач вида:
    # "В треугольнике ABC угол C = 90, BC = 12, sin A = 4/11, найдите AB"
    # или «угол C равен 90°» (без '=' между C и 90) — иначе WA получает кривой NLP-запрос.
    # Убираем LaTeX-$ чтобы паттерны видели BC, AB, sin A; подчищаем частые TeX-кусочки.
    raw_strip = compact_spaces(raw.replace("$", " "))
    raw_strip = re.sub(r"\\(sin|cos|tan|cot)\b", r"\1", raw_strip, flags=re.IGNORECASE)
    raw_strip = re.sub(
        r"\\frac\s*\{\s*([0-9]+(?:[.,][0-9]+)?)\s*\}\s*\{\s*([0-9]+(?:[.,][0-9]+)?)\s*\}",
        r"\1/\2",
        raw_strip,
        flags=re.IGNORECASE,
    )
    raw_strip = re.sub(r"\^\\(?:circ|CIRC)\b", "", raw_strip, flags=re.IGNORECASE)
    upper_orig = raw_strip.upper()
    # Угол при C: кириллическая С и латинская C
    _c_vertex = "СC"
    right_c = bool(
        re.search(
            rf"(?:УГОЛ\s*[{_c_vertex}]\s*(?:=\s*|РАВЕН\s*)90(?:\s*(?:°|ГРАД(?:УС(?:ОВ)?)?))?)",
            upper_orig,
            flags=re.IGNORECASE,
        )
        or re.search(
            rf"(?:^|[\s,.])[{_c_vertex}]\s*(?:=\s*|РАВЕН\s*)90(?:\s*(?:°|ГРАД(?:УС(?:ОВ)?)?))?",
            upper_orig,
        )
        or re.search(rf"∠\s*[{_c_vertex}]\s*=\s*90", upper_orig)
    )

    latin_vertices = _latinize_triangle_vertex_tokens(upper_orig).replace("TG", "TAN").replace("CTG", "COT")
    upper_compact = compact_spaces(latin_vertices)

    trig_m = re.search(
        r"\b(SIN|COS|TAN|COT)\s*\(?\s*([ABC])\s*\)?\s*=\s*([0-9]+(?:[.,][0-9]+)?)\s*/\s*([0-9]+(?:[.,][0-9]+)?)",
        upper_compact,
    )
    known_m = re.search(r"\b([ABC]{2})\s*=\s*([0-9]+(?:[.,][0-9]+)?)", upper_compact)
    find_m = re.search(r"(?:НАЙДИТЕ|НAЙДИТЕ|FIND)\s*([ABCАВС]{2})\b", upper_orig, flags=re.IGNORECASE)

    if trig_m and known_m and right_c:
        trig, angle, n_s, d_s = trig_m.groups()
        fixed = _maybe_fix_trig_den_vs_known_side(trig, angle, n_s, d_s, known_m.group(1), known_m.group(2))
        if fixed:
            n_s, d_s = fixed
        n = n_s.replace(",", ".")
        d = d_s.replace(",", ".")
        known_side = known_m.group(1)
        known_val = known_m.group(2).replace(",", ".")
        ratio_by_key = {
            ("SIN", "A"): ("BC", "AB"),
            ("COS", "A"): ("AC", "AB"),
            ("TAN", "A"): ("BC", "AC"),
            ("COT", "A"): ("AC", "BC"),
            ("SIN", "B"): ("AC", "AB"),
            ("COS", "B"): ("BC", "AB"),
            ("TAN", "B"): ("AC", "BC"),
            ("COT", "B"): ("BC", "AC"),
        }
        ratio = ratio_by_key.get((trig, angle))
        if ratio:
            left_num, left_den = ratio

            target_side = ""
            if find_m:
                target_side = find_m.group(1).translate(_CYR_VERTEX_UPPER_TO_LAT)
            else:
                # Если "найдите ..." не распознано OCR-ом, выводим неизвестную сторону из отношения.
                if known_side == left_num:
                    target_side = left_den
                elif known_side == left_den:
                    target_side = left_num

            # Хотим выражение ровно по целевой стороне, если она участвует в отношении.
            if target_side in ratio and known_side in ratio:
                # Преобразуем отношение в численное выражение, чтобы WA отдал короткий ответ.
                # left_num/left_den = n/d
                if target_side == left_den and known_side == left_num:
                    # known/target = n/d => target = known*d/n
                    return f"({known_val}*{d})/({n})"
                if target_side == left_num and known_side == left_den:
                    # target/known = n/d => target = known*n/d
                    return f"({known_val}*{n})/({d})"
                expr_num = known_val if left_num == known_side else left_num
                expr_den = known_val if left_den == known_side else left_den
                return f"solve for x: {expr_num}/{expr_den} = {n}/{d}"

    def _cleanup_line(raw_line: str) -> str:
        line = normalize_math_ocr(raw_line)
        line = compact_spaces(line)
        # Убираем маркеры вариантов ответа/нумерации и UI-шум.
        line = re.sub(r"^\s*[A-EА-Е]\s*[).:-]\s*", "", line, flags=re.IGNORECASE)
        line = re.sub(r"^\s*\d+\s*[).:-]\s*", "", line)
        line = re.sub(
            r"(?i)\b(выберите|вариант|ответ|правильный|пояснение|комментарий|submit|share|like|comment)\b",
            " ",
            line,
        )
        return compact_spaces(line)

    def _line_score(raw_line: str) -> int:
        line = _cleanup_line(raw_line)
        if not line:
            return -10
        math_marks = len(re.findall(r"[=+\-*/^()√π\d]", line))
        word_marks = len(re.findall(r"[A-Za-zА-Яа-я]{3,}", line))
        score = math_marks * 3 - word_marks
        if "=" in line:
            score += 5
        if re.search(r"(реши|вычисл|найд|уравн|x|y|z|sin|cos|tan|sqrt|log|ln)", line, flags=re.IGNORECASE):
            score += 4
        return score

    # Важно: работаем с оригинальными строками OCR (а не compact всей строки, где уже нет переносов).
    lines = [x.strip() for x in raw.splitlines() if x and x.strip()]
    if not lines:
        lines = [raw]
    # Часто OCR/условие в одной строке через запятые — дробим на сегменты.
    segments: list[str] = []
    for ln in lines:
        for part in re.split(r"[;,]", ln):
            p = part.strip()
            if p:
                segments.append(p)
    lines = segments or lines

    # Берём наиболее "математическую" строку.
    scored: list[tuple[int, str]] = []
    for line in lines:
        if len(line) < 5:
            continue
        candidate = _cleanup_line(line)
        if re.search(r"[=+\-*/^()√π0-9]", candidate):
            scored.append((_line_score(candidate), candidate))

    if scored:
        scored.sort(key=lambda x: x[0], reverse=True)
        best = scored[0][1]
        # Если есть длинный текст с уравнением, срезаем до математического "ядра".
        m = re.search(r"([A-Za-zА-Яа-я]?\s*[\w().√π+\-*/^ ]{2,}\s*=\s*[\w().√π+\-*/^ ]{1,})", best)
        if m:
            best = compact_spaces(m.group(1))
        return best[:280]

    # Если строка не выделилась — даём WA компактный очищенный текст целиком.
    return _cleanup_line(raw)[:280]


def ai_math_filter_prompt(task_text: str) -> str:
    clean = compact_spaces(task_text)
    return (
        "Ты готовишь ОДНУ строку запроса для Wolfram Alpha API, чтобы получить ЧИСЛОВОЙ (или краткий символьный) ответ.\n"
        "Запрещено: пересказывать условие словами, писать русские предложения, варианты A/B/C, слово «найдите».\n"
        "Разрешено только одно из:\n"
        "1) Чистое выражение для вычисления в ASCII, например (12*11)/4 или sin(pi/6)*10;\n"
        "2) Одна короткая англоязычная формулировка Wolfram, которая явно даёт число (solve/evaluate/N[…]).\n"
        "Если в △ABC прямой угол при C и дан sin A=a/b и противолежащий к углу A катет BC=T, то гипотенуза "
        "AB=T*b/a — запрос делай как (T*b)/a или полное умножение/деление без лишних символов.\n"
        "Выведи ровно одну строку, без кавычек и комментариев.\n\n"
        f"Текст задачи:\n{clean}"
    )


WA_MATH_EXTRACT_SYSTEM = (
    "Ты помощник для Wolfram Alpha API. Из текста задачи выводишь ровно одну строку: "
    "либо вычислимое выражение в ASCII, либо короткую англоязычную команду Wolfram для числового ответа. "
    "Не пересказывай условие словами, не используй русские предложения. "
    "Если прямой угол при вершине C в △ABC: sin A = BC/AB, cos A = AC/AB; для AB из BC и sin A=a/b выводи "
    "арифметику вида (BC*b)/a."
)


def extract_math_query_with_ai(task_text: str, mode: str = "single") -> str:
    """
    Пытаемся получить "чистый" математический запрос к Wolfram через доступный ИИ-провайдер.
    Если не получилось — возвращаем эвристический prepare_wolfram_query(...).
    """
    base_query = prepare_wolfram_query(task_text)
    if not task_text.strip():
        return base_query

    prompt = ai_math_filter_prompt(task_text)

    # Приоритет: GitHub (стабилен по региону) -> DeepSeek -> Gemini -> GigaChat.
    try:
        if CONFIG.github_token:
            payload = {
                "model": CONFIG.github_model,
                "temperature": 0,
                "top_p": 1,
                "max_tokens": min(220, CONFIG.response_max_tokens),
                "stream": False,
                "messages": [
                    {"role": "system", "content": WA_MATH_EXTRACT_SYSTEM},
                    {"role": "user", "content": prompt},
                ],
            }
            raw = github_models_send_chat_completions(payload)
            cleaned = prepare_wolfram_query(raw)
            if cleaned:
                return cleaned
    except Exception:
        pass

    try:
        if CONFIG.deepseek_api_key:
            payload = {
                "model": CONFIG.deepseek_model,
                "temperature": 0,
                "max_tokens": min(220, CONFIG.response_max_tokens),
                "stream": False,
                "messages": [
                    {"role": "system", "content": WA_MATH_EXTRACT_SYSTEM},
                    {"role": "user", "content": prompt},
                ],
            }
            raw = deepseek_send_chat_completions(payload)
            cleaned = prepare_wolfram_query(raw)
            if cleaned:
                return cleaned
    except Exception:
        pass

    try:
        if CONFIG.gemini_api_key:
            payload = {
                "system_instruction": {"parts": [{"text": WA_MATH_EXTRACT_SYSTEM}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": min(220, CONFIG.response_max_tokens)},
            }
            raw = gemini_send_chat_completions(payload)
            cleaned = prepare_wolfram_query(raw)
            if cleaned:
                return cleaned
    except Exception:
        pass

    try:
        if CONFIG.gigachat_credentials or CONFIG.gigachat_api_key:
            payload = {
                "model": CONFIG.gigachat_model,
                "temperature": 0,
                "max_tokens": min(220, CONFIG.response_max_tokens),
                "stream": False,
                "messages": [
                    {"role": "system", "content": WA_MATH_EXTRACT_SYSTEM},
                    {"role": "user", "content": prompt},
                ],
            }
            raw = gigachat_send_chat_completions(payload)
            cleaned = prepare_wolfram_query(raw)
            if cleaned:
                return cleaned
    except Exception:
        pass

    return base_query


def extract_math_query_from_image_with_ai(image_path: str, mode: str = "single") -> str:
    """
    Более точное извлечение мат. запроса напрямую из картинки (минуя OCR-ошибки).
    Используется в Enter-режиме перед Wolfram, если доступен vision-провайдер.
    """
    if not image_path or (not os.path.exists(image_path)):
        return ""

    prompt = (
        "На скриншоте школьная математика. Составь ОДНУ строку запроса для Wolfram Alpha, чтобы получить ЧИСЛОВОЙ ответ.\n"
        "Только выражение в ASCII (например (12*11)/4) или одна короткая англоязычная команда solve/evaluate/N[…].\n"
        "Запрещено пересказывать условие по-русски. Без комментариев и без вариантов ответа."
    )

    # Приоритет vision: GitHub Models -> Gemini.
    try:
        if CONFIG.github_token:
            mime = mimetypes.guess_type(image_path)[0] or "image/png"
            with open(image_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("ascii")
            data_url = f"data:{mime};base64,{b64}"
            payload = {
                "model": CONFIG.github_model,
                "temperature": 0,
                "top_p": 1,
                "max_tokens": min(220, CONFIG.response_max_tokens),
                "stream": False,
                "messages": [
                    {"role": "system", "content": WA_MATH_EXTRACT_SYSTEM},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    },
                ],
            }
            raw = github_models_send_chat_completions(payload)
            cleaned = prepare_wolfram_query(raw)
            if cleaned:
                return cleaned
    except Exception:
        pass

    try:
        if CONFIG.gemini_api_key:
            mime = mimetypes.guess_type(image_path)[0] or "image/png"
            with open(image_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode("ascii")
            payload = {
                "system_instruction": {"parts": [{"text": WA_MATH_EXTRACT_SYSTEM}]},
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"text": prompt},
                            {"inline_data": {"mime_type": mime, "data": b64}},
                        ],
                    }
                ],
                "generationConfig": {"temperature": 0, "maxOutputTokens": min(220, CONFIG.response_max_tokens)},
            }
            raw = gemini_send_chat_completions(payload)
            cleaned = prepare_wolfram_query(raw)
            if cleaned:
                return cleaned
    except Exception:
        pass

    return ""


def wolfram_query_result(task_text: str, force: bool = False) -> str:
    STATE.wolfram_last_error = ""
    if not CONFIG.wolfram_app_id:
        STATE.wolfram_last_error = "WOLFRAM_APP_ID не задан."
        return ""
    if (not force) and (not is_math_like_text(task_text)):
        STATE.wolfram_last_error = "Текст не распознан как математический."
        return ""

    query = prepare_wolfram_query(task_text)
    if not query:
        STATE.wolfram_last_error = "После OCR не удалось собрать корректный математический запрос."
        return ""

    verify_arg = gigachat_verify_arg()
    short_answer_status = 0
    try:
        response = requests.get(
            "https://api.wolframalpha.com/v1/result",
            params={"appid": CONFIG.wolfram_app_id, "i": query, "units": "metric"},
            timeout=CONFIG.wolfram_timeout_s,
            verify=verify_arg,
        )
        if response.status_code == 200:
            ans = compact_spaces(response.text)
            if not is_unhelpful_wolfram_answer(ans):
                return ans
        short_answer_status = int(response.status_code or 0)
        if short_answer_status == 501:
            # Для v1/result это обычная ситуация: нет "short answer" в этом формате.
            STATE.wolfram_last_error = "v1/result: для этого запроса нет short-answer, пробуем расширенный разбор."
        else:
            STATE.wolfram_last_error = f"v1/result HTTP {short_answer_status}"
    except requests.exceptions.RequestException:
        STATE.wolfram_last_error = "Сетевая ошибка/таймаут при v1/result."

    # Fallback: JSON pods, если v1/result не дал короткий ответ.
    try:
        response = requests.get(
            "https://api.wolframalpha.com/v2/query",
            params={
                "appid": CONFIG.wolfram_app_id,
                "input": query,
                "output": "json",
                "format": "plaintext,minput,moutput",
                "reinterpret": "true",
            },
            timeout=CONFIG.wolfram_timeout_s,
            verify=verify_arg,
        )
    except requests.exceptions.Timeout:
        STATE.wolfram_last_error = "Таймаут при v2/query."
        return ""
    except requests.exceptions.RequestException as error:
        STATE.wolfram_last_error = f"Сетевая ошибка v2/query: {error}"
        return ""

    if response.status_code >= 400:
        short = compact_spaces((response.text or "")[:180])
        if short:
            STATE.wolfram_last_error = f"v2/query HTTP {response.status_code}: {short}"
        else:
            STATE.wolfram_last_error = f"v2/query HTTP {response.status_code}"
        return ""

    body: dict = {}
    try:
        body = response.json()
    except ValueError:
        # Иногда API может вернуть не-JSON. Пробуем вытащить plaintext из XML.
        xml_text = response.text or ""
        xml_plain = re.findall(r"<plaintext>(.*?)</plaintext>", xml_text, flags=re.DOTALL)
        xml_plain = [compact_spaces(x) for x in xml_plain if compact_spaces(x)]
        if xml_plain:
            for cand in xml_plain:
                if not is_unhelpful_wolfram_answer(cand):
                    return cand
        STATE.wolfram_last_error = "v2/query вернул не-JSON и без plaintext в XML."
        return ""

    def _pick_from_queryresult(qr: dict) -> str:
        pods = qr.get("pods") or []
        if not isinstance(pods, list):
            return ""

        best_score: int | None = None
        best_value = ""
        for pod in pods:
            if not isinstance(pod, dict):
                continue
            title_raw = str(pod.get("title") or "")
            title_bonus = _wolfram_pod_title_rank(title_raw)
            subpods = pod.get("subpods") or []
            if not isinstance(subpods, list):
                continue
            for sp in subpods:
                if not isinstance(sp, dict):
                    continue
                # plaintext обычно ближе к «ответу для человека»; moutput — к CAS; minput — запрос.
                fields = (
                    compact_spaces(str(sp.get("plaintext") or "")),
                    compact_spaces(str(sp.get("moutput") or "")),
                    compact_spaces(str(sp.get("minput") or "")),
                )
                for source_idx, value in enumerate(fields):
                    if not value:
                        continue
                    q = _wolfram_plaintext_quality(value)
                    if q <= -1000:
                        continue
                    source_bonus = (24, 12, 0)[source_idx]
                    score = title_bonus + q + source_bonus
                    if best_score is None or score > best_score:
                        best_score = score
                        best_value = value
        # Отсекаем «шум» (например длинный plaintext без цифр и без bonus-пода).
        if best_score is None or best_score < 80:
            return ""
        return best_value

    qres = (((body or {}).get("queryresult")) or {})
    direct = _pick_from_queryresult(qres)
    if direct and (not is_unhelpful_wolfram_answer(direct)):
        return direct

    # Доп.попытка: если WA дал didyoumeans, отправляем второй запрос по подсказке.
    didyou = qres.get("didyoumeans") or []
    if isinstance(didyou, list) and didyou:
        first = didyou[0]
        hint = ""
        if isinstance(first, dict):
            hint = compact_spaces(str(first.get("val") or ""))
        elif isinstance(first, str):
            hint = compact_spaces(first)
        if hint:
            try:
                retry = requests.get(
                    "https://api.wolframalpha.com/v2/query",
                    params={
                        "appid": CONFIG.wolfram_app_id,
                        "input": hint,
                        "output": "json",
                        "format": "plaintext,minput,moutput",
                        "reinterpret": "true",
                    },
                    timeout=CONFIG.wolfram_timeout_s,
                    verify=verify_arg,
                )
                if retry.status_code < 400:
                    retry_body = retry.json()
                    retry_qr = (((retry_body or {}).get("queryresult")) or {})
                    from_hint = _pick_from_queryresult(retry_qr)
                    if from_hint and not is_unhelpful_wolfram_answer(from_hint):
                        return from_hint
                    STATE.wolfram_last_error = f"Wolfram не понял ввод. Подсказка: {hint}"
                else:
                    STATE.wolfram_last_error = f"Wolfram didyoumean retry HTTP {retry.status_code}"
            except Exception:
                STATE.wolfram_last_error = f"Wolfram не понял ввод. Подсказка: {hint}"

    # Дополнительный fallback: spoken endpoint иногда отдаёт ответ, когда pods пустые.
    try:
        spoken = requests.get(
            "https://api.wolframalpha.com/v1/spoken",
            params={"appid": CONFIG.wolfram_app_id, "i": query},
            timeout=CONFIG.wolfram_timeout_s,
            verify=verify_arg,
        )
        if spoken.status_code == 200:
            spoken_text = compact_spaces(spoken.text or "")
            if spoken_text and spoken_text.lower() not in ("no spoken result available", "wolfram alpha did not understand your input"):
                    if not is_unhelpful_wolfram_answer(spoken_text):
                        return spoken_text
    except requests.exceptions.RequestException:
        pass

    if not qres.get("success", False):
        if isinstance(didyou, list) and didyou:
            first = didyou[0]
            if isinstance(first, dict):
                hint = compact_spaces(str(first.get("val") or ""))
                if hint:
                    STATE.wolfram_last_error = f"Wolfram не понял ввод. Подсказка: {hint}"
                else:
                    STATE.wolfram_last_error = "Wolfram не понял ввод."
            else:
                STATE.wolfram_last_error = "Wolfram не понял ввод."
        else:
            # Если v1 вернул 501, а v2 тоже не понял — даём честную объединённую причину.
            if short_answer_status == 501:
                STATE.wolfram_last_error = (
                    "Wolfram не распознал OCR-запрос (v1 short-answer недоступен, v2 parse неуспешен)."
                )
            else:
                STATE.wolfram_last_error = "Wolfram не смог интерпретировать запрос."
    pods = qres.get("pods") or []
    if not isinstance(pods, list):
        if short_answer_status == 501:
            STATE.wolfram_last_error = "v1 short-answer недоступен, а в v2 нет pods с данными."
        elif not STATE.wolfram_last_error:
            STATE.wolfram_last_error = "В ответе Wolfram нет pods с данными."
        return ""
    if short_answer_status == 501:
        STATE.wolfram_last_error = "v1 short-answer недоступен, а v2/spoken не вернули полезных данных."
    elif not STATE.wolfram_last_error:
        STATE.wolfram_last_error = "Wolfram вернул ответ без извлекаемых полей (plaintext/minput/moutput)."
    return ""


def gemini_send_chat_completions(payload: dict) -> str:
    url = f"{CONFIG.gemini_base_url}/models/{CONFIG.gemini_model}:generateContent"
    proxies = gemini_request_proxies()

    attempts = max(1, CONFIG.gemini_retries + 1)
    for attempt in range(1, attempts + 1):
        try:
            STATE.gemini_last_error = ""
            request_kwargs = {
                "params": {"key": CONFIG.gemini_api_key},
                "json": payload,
                "headers": {"Content-Type": "application/json"},
                "timeout": CONFIG.gemini_timeout_s,
                "verify": gigachat_verify_arg(),
            }
            if proxies is not None:
                request_kwargs["proxies"] = proxies

            response = requests.post(url, **request_kwargs)
            response.raise_for_status()
            return parse_gemini_answer(response.json())
        except requests.exceptions.Timeout as error:
            # Таймауты часто проходят после повторного запроса (особенно через VPN).
            if attempt < attempts:
                wait_s = min(10.0, CONFIG.gemini_retry_backoff_s * attempt)
                print(
                    f"⏳ Gemini timeout ({CONFIG.gemini_timeout_s:.0f}s), "
                    f"повтор {attempt}/{attempts} через {wait_s:.1f}s..."
                )
                time.sleep(wait_s)
                continue
            STATE.gemini_last_error = str(error)
            print(f"⚠️ Ошибка запроса Gemini (timeout): {error}")
            return ""
        except requests.exceptions.HTTPError as error:
            # Для части HTTP-ошибок (особенно 503/high demand) полезен короткий повтор.
            print(f"⚠️ Ошибка запроса Gemini: {error}")
            try:
                STATE.gemini_last_error = str(error)
                resp = getattr(error, "response", None)
                status = int(getattr(resp, "status_code", 0) or 0) if resp is not None else 0
                if resp is not None and resp.text:
                    STATE.gemini_last_error = resp.text[:2000]
                    print(f"   {resp.text[:500]}")
                body = (STATE.gemini_last_error or "").lower()
                transient = (
                    status in (500, 502, 503, 504)
                    or "high demand" in body
                    or "status\": \"unavailable\"" in body
                    or "temporarily unavailable" in body
                )
                if transient and attempt < attempts:
                    wait_s = min(12.0, max(1.2, CONFIG.gemini_retry_backoff_s * (attempt + 0.6)))
                    print(
                        f"⏳ Gemini временно недоступен (HTTP {status or 'ERR'}), "
                        f"повтор {attempt}/{attempts} через {wait_s:.1f}s..."
                    )
                    time.sleep(wait_s)
                    continue
            except Exception:
                pass
            return ""
        except requests.exceptions.RequestException as error:
            print(f"⚠️ Ошибка запроса Gemini: {error}")
            try:
                STATE.gemini_last_error = str(error)
                resp = getattr(error, "response", None)
                if resp is not None and resp.text:
                    STATE.gemini_last_error = resp.text[:2000]
                    print(f"   {resp.text[:500]}")
            except Exception:
                pass
            return ""


def gemini_is_overloaded_error(error_text: str) -> bool:
    err = (error_text or "").lower()
    return (
        ("\"code\": 503" in err or " 503 " in err or "status\": \"unavailable\"" in err)
        and ("high demand" in err or "experiencing high demand" in err or "unavailable" in err)
    )


def solve_with_gemini_vision(image_path: str, mode: str = "single") -> str:
    """Gemini vision: отправка скрина напрямую без OCR."""
    m = normalize_capture_mode(mode)
    cache_key = f"gemini-img:{image_file_cache_key(image_path)}:{m}:{CONFIG.gemini_model}"
    if cache_key in STATE.answer_cache:
        return STATE.answer_cache[cache_key]
    raw = gemini_send_chat_completions(gemini_vision_payload(image_path, m))
    if not raw:
        # Быстрый fallback, чтобы не ждать (например, quota/rate-limit/restricted access).
        err = STATE.gemini_last_error or ""
        if gemini_is_overloaded_error(err):
            if m == "multi_mcq":
                # Практический fallback: если "-" попал в перегрузку, пробуем более лёгкий профиль "=".
                print("↪️ Gemini 503 в режиме '-' — пробуем повтор с профилем '=' (multi).")
                raw_retry = gemini_send_chat_completions(gemini_vision_payload(image_path, "multi"))
                if raw_retry:
                    answer = normalize_answer(raw_retry, CONFIG.fallback_answer, m)
                    STATE.answer_cache[cache_key] = answer
                    return answer
            print("↪️ Gemini временно перегружен (503/high demand) — верните запрос ещё раз.")
            return "повторите запрос"
        is_location = "User location is not supported" in err
        is_quota = ("429" in err) or ("RESOURCE_EXHAUSTED" in err) or ("Too Many Requests" in err)
        if is_location or is_quota:
            why = "локации" if is_location else "квоты/лимита"
            if CONFIG.github_token:
                print(
                    f"↪️ Gemini недоступен ({why}) — пробуем {model_label_for('github')}."
                )
            elif CONFIG.gigachat_credentials or CONFIG.gigachat_api_key:
                print(
                    f"↪️ Gemini недоступен ({why}) — пробуем {model_label_for('gigachat')}."
                )
            if CONFIG.github_token:
                ans = solve_with_github_vision(image_path, m)
                STATE.answer_cache[cache_key] = ans
                return ans
            if CONFIG.gigachat_credentials or CONFIG.gigachat_api_key:
                ans = solve_with_gigachat_vision(image_path, m)
                STATE.answer_cache[cache_key] = ans
                return ans
    answer = normalize_answer(raw, CONFIG.fallback_answer, m)
    STATE.answer_cache[cache_key] = answer
    return answer


def github_models_payload(task_text: str, mode: str = "single") -> dict:
    m = normalize_capture_mode(mode)
    system = shared_system_content() + gigachat_mode_suffix(m)
    return {
        "model": CONFIG.github_model,
        "temperature": CONFIG.github_temperature,
        "top_p": CONFIG.github_top_p,
        "max_tokens": github_models_max_tokens(m),
        "stream": False,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": f"Текст задания:\n{task_text}"},
        ],
    }


def github_models_vision_payload(image_path: str, mode: str = "single") -> dict:
    m = normalize_capture_mode(mode)
    system = shared_system_content() + gigachat_mode_suffix(m)
    mime = mimetypes.guess_type(image_path)[0] or "image/png"
    with open(image_path, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    data_url = f"data:{mime};base64,{b64}"
    return {
        "model": CONFIG.github_model,
        "temperature": CONFIG.github_temperature,
        "top_p": CONFIG.github_top_p,
        "max_tokens": github_models_max_tokens(m),
        "stream": False,
        "messages": [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": gigachat_vision_user_prompt(m)},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ],
    }


def github_models_send_chat_completions(payload: dict) -> str:
    """OpenAI-compatible /chat/completions for GitHub Models."""
    url = f"{CONFIG.github_base_url}/chat/completions"
    verify_arg = gigachat_verify_arg()
    STATE.github_last_http_status = 0
    attempts = max(1, CONFIG.github_retries + 1)
    for attempt in range(1, attempts + 1):
        try:
            response = requests.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {CONFIG.github_token}",
                    "Content-Type": "application/json",
                },
                timeout=CONFIG.github_timeout_s,
                verify=verify_arg,
            )
            response.raise_for_status()
            return parse_gigachat_answer(response.json())
        except requests.exceptions.Timeout as error:
            if attempt < attempts:
                wait_s = min(8.0, 1.5 * attempt)
                print(
                    f"⏳ GitHub Models timeout ({CONFIG.github_timeout_s:.0f}s), "
                    f"повтор {attempt}/{attempts - 1} через {wait_s:.1f}s..."
                )
                time.sleep(wait_s)
                continue
            print(f"⚠️ Ошибка запроса GitHub Models: {error}")
            return ""
        except requests.exceptions.HTTPError as error:
            status = getattr(error.response, "status_code", None) or 0
            STATE.github_last_http_status = int(status)
            if status == 429:
                # Специальный backoff для rate-limit GitHub Models.
                schedule = [2.0, 5.0, 10.0]
                retry_idx = attempt - 1
                if attempt < attempts and retry_idx < len(schedule):
                    wait_s = schedule[retry_idx]
                    print(
                        f"⏳ GitHub Models rate-limit (429), "
                        f"повтор через {wait_s:.0f}s ({attempt}/{len(schedule)})..."
                    )
                    time.sleep(wait_s)
                    continue
            print(f"⚠️ Ошибка запроса GitHub Models: {error}")
            try:
                resp = getattr(error, "response", None)
                if resp is not None and resp.text:
                    print(f"   {resp.text[:500]}")
            except Exception:
                pass
            return ""
        except requests.exceptions.RequestException as error:
            print(f"⚠️ Ошибка запроса GitHub Models: {error}")
            try:
                resp = getattr(error, "response", None)
                if resp is not None and resp.text:
                    print(f"   {resp.text[:500]}")
            except Exception:
                pass
            return ""
    return ""


def gigachat_send_chat_completions(payload: dict) -> str:
    """Сырой текст ответа ассистента или пустая строка при ошибке."""
    url = f"{CONFIG.gigachat_base_url}/chat/completions"
    verify_arg = gigachat_verify_arg()
    try:
        response = requests.post(
            url,
            json=payload,
            headers=gigachat_headers(),
            timeout=CONFIG.request_timeout_s,
            verify=verify_arg,
        )
        response.raise_for_status()
        return parse_gigachat_answer(response.json())
    except requests.exceptions.HTTPError as error:
        status = getattr(error.response, "status_code", None)
        if status == 401 and CONFIG.gigachat_api_key and not CONFIG.gigachat_credentials:
            try:
                token = request_oauth_token(CONFIG.gigachat_api_key)
                retry_response = requests.post(
                    url,
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    timeout=CONFIG.request_timeout_s,
                    verify=verify_arg,
                )
                retry_response.raise_for_status()
                return parse_gigachat_answer(retry_response.json())
            except Exception:
                print("⚠️ 401: ключ не подошел ни как Bearer, ни как OAuth credentials.")
                print("   Нужны корректные GIGACHAT_CREDENTIALS или валидный Bearer токен в GIGACHAT_API_KEY.")
                return ""
        else:
            print(f"⚠️ Ошибка запроса GigaChat: {error}")
            try:
                if error.response is not None and error.response.text:
                    print(f"   {error.response.text[:500]}")
            except Exception:
                pass
        return ""
    except requests.exceptions.SSLError as error:
        print(f"⚠️ SSL ошибка GigaChat: {error}")
        print("   Подсказка: задайте GIGACHAT_CA_BUNDLE=/path/to/cert.pem или GIGACHAT_VERIFY_SSL=0")
        return ""
    except requests.exceptions.RequestException as error:
        print(f"⚠️ Ошибка запроса GigaChat: {error}")
        return ""


def upload_screen_to_gigachat(file_path: str) -> str:
    """POST /files, возвращает id файла или пустую строку."""
    url = f"{CONFIG.gigachat_base_url}/files"
    verify_arg = gigachat_verify_arg()
    name = os.path.basename(file_path) or "screen.png"

    def _post_bearer(bearer: str) -> requests.Response:
        with open(file_path, "rb") as file_obj:
            return requests.post(
                url,
                headers={
                    "Authorization": f"Bearer {bearer}",
                    "RqUID": str(uuid.uuid4()),
                },
                files={"file": (name, file_obj, "image/png")},
                data={"purpose": "general"},
                timeout=CONFIG.request_timeout_s,
                verify=verify_arg,
            )

    try:
        response = _post_bearer(get_gigachat_bearer_token())
        if response.status_code == 401 and CONFIG.gigachat_api_key and not CONFIG.gigachat_credentials:
            try:
                response = _post_bearer(request_oauth_token(CONFIG.gigachat_api_key))
            except Exception:
                pass
        response.raise_for_status()
    except requests.exceptions.RequestException as error:
        print(f"⚠️ Загрузка скриншота в GigaChat: {error}")
        try:
            resp = getattr(error, "response", None)
            if resp is not None and resp.text:
                print(f"   {resp.text[:400]}")
        except Exception:
            pass
        return ""

    try:
        body = response.json()
    except Exception:
        print("⚠️ GigaChat: неверный JSON при загрузке файла")
        return ""

    file_id = (body.get("id") or "").strip() if isinstance(body, dict) else ""
    if not file_id:
        print("⚠️ GigaChat: в ответе на загрузку файла нет id")
    return file_id


def gigachat_delete_file_best_effort(file_id: str) -> None:
    if not file_id:
        return
    url = f"{CONFIG.gigachat_base_url}/files/{file_id}/delete"
    verify_arg = gigachat_verify_arg()
    try:
        requests.post(
            url,
            headers={"Authorization": f"Bearer {get_gigachat_bearer_token()}"},
            timeout=15,
            verify=verify_arg,
        )
    except Exception:
        pass


def image_file_cache_key(file_path: str) -> str:
    digest = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def solve_with_gigachat(task_text: str, mode: str = "single") -> str:
    if not task_text.strip():
        return CONFIG.fallback_answer

    m = normalize_capture_mode(mode)
    cache_key = f"{CONFIG.ai_provider}:{text_cache_key(task_text, m)}"
    if cache_key in STATE.answer_cache:
        return STATE.answer_cache[cache_key]

    # В режиме Enter (математика) сначала пробуем WolframAlpha, если настроен.
    if m == "single" and CONFIG.wolfram_app_id:
        wa_task = extract_math_query_with_ai(task_text, m)
        wa = wolfram_query_result(wa_task or task_text, force=True)
        if wa:
            answer = normalize_answer(wa, CONFIG.fallback_answer, m)
            STATE.answer_cache[cache_key] = answer
            print("🧮 WolframAlpha: использован математический решатель.")
            return answer

    if using_github_models():
        raw = github_models_send_chat_completions(github_models_payload(task_text, m))
        if not raw:
            print(
                f"⚠️ GitHub Models не ответил — в режиме 'только {CONFIG.github_model}' "
                "fallback отключён."
            )
    elif using_gemini():
        raw = gemini_send_chat_completions(gemini_payload(task_text, m))
        if not raw and (CONFIG.gigachat_credentials or CONFIG.gigachat_api_key):
            print(f"↪️ Gemini недоступен, пробуем {model_label_for('gigachat')} (text fallback)...")
            raw = gigachat_send_chat_completions(gigachat_payload(task_text, m))
    elif using_deepseek():
        raw = deepseek_send_chat_completions(deepseek_payload(task_text, m))
        # Если DeepSeek недоступен (например, 402 Insufficient Balance), пробуем GigaChat как fallback.
        if not raw and (CONFIG.gigachat_credentials or CONFIG.gigachat_api_key):
            print(f"↪️ DeepSeek недоступен, пробуем {model_label_for('gigachat')} (text fallback)...")
            raw = gigachat_send_chat_completions(gigachat_payload(task_text, m))
    else:
        raw = gigachat_send_chat_completions(gigachat_payload(task_text, m))
    answer = normalize_answer(raw, CONFIG.fallback_answer, m)
    STATE.answer_cache[cache_key] = answer
    return answer


def solve_general_multi_text_chain(task_text: str, mode: str = "multi") -> str:
    """Клавиша '=': после OCR — Gemini (текст), затем GitHub, затем GigaChat / DeepSeek."""
    if not compact_spaces(task_text or ""):
        return CONFIG.fallback_answer

    m = normalize_capture_mode(mode)
    fb = CONFIG.fallback_answer
    cache_key = f"multi-eq-txt:{text_cache_key(task_text, m)}"
    if cache_key in STATE.answer_cache:
        STATE.last_answer_source = "кэш (=, текст OCR)"
        return STATE.answer_cache[cache_key]

    if CONFIG.gemini_api_key:
        raw = gemini_send_chat_completions(gemini_payload(task_text, m))
        ans = normalize_answer(raw, fb, m)
        if compact_spaces(ans) and ans != fb:
            STATE.last_answer_source = f"Gemini ({CONFIG.gemini_model}), текст"
            print(f"📎 Ответ от: {STATE.last_answer_source}")
            STATE.answer_cache[cache_key] = ans
            return ans
        print("↪️ Gemini (текст), режим '=': пробуем GitHub Models...")

    if CONFIG.github_token:
        raw = github_models_send_chat_completions(github_models_payload(task_text, m))
        ans = normalize_answer(raw, fb, m)
        if compact_spaces(ans) and ans != fb:
            STATE.last_answer_source = f"GitHub Models ({CONFIG.github_model}), текст"
            print(f"📎 Ответ от: {STATE.last_answer_source}")
            STATE.answer_cache[cache_key] = ans
            return ans
        print("↪️ GitHub Models (текст), режим '=': пробуем GigaChat...")

    raw_tail = ""
    tail_label = ""
    if CONFIG.gigachat_credentials or CONFIG.gigachat_api_key:
        raw_tail = gigachat_send_chat_completions(gigachat_payload(task_text, m))
        tail_label = f"GigaChat ({CONFIG.gigachat_model})"
    elif using_deepseek() and CONFIG.deepseek_api_key:
        raw_tail = deepseek_send_chat_completions(deepseek_payload(task_text, m))
        tail_label = f"DeepSeek ({CONFIG.deepseek_model})"

    ans = normalize_answer(raw_tail, fb, m)
    if compact_spaces(ans) and ans != fb and tail_label:
        STATE.last_answer_source = f"{tail_label}, текст"
        print(f"📎 Ответ от: {STATE.last_answer_source}")
    elif tail_label:
        STATE.last_answer_source = f"{tail_label}, текст (пустой ответ)"
    elif not tail_label:
        STATE.last_answer_source = "не удалось (нет Gemini/GitHub и запасного провайдера)"
    STATE.answer_cache[cache_key] = ans
    return ans


def solve_with_gigachat_vision(image_path: str, mode: str = "single") -> str:
    """Загрузка PNG в GigaChat и запрос с attachments; файл затем удаляется (best effort)."""
    m = normalize_capture_mode(mode)
    cache_key = f"img:{image_file_cache_key(image_path)}:{m}"
    if cache_key in STATE.answer_cache:
        return STATE.answer_cache[cache_key]

    file_id = upload_screen_to_gigachat(image_path)
    if not file_id:
        return CONFIG.fallback_answer

    answer = CONFIG.fallback_answer
    try:
        raw = gigachat_send_chat_completions(gigachat_payload_with_image(file_id, m))
        answer = normalize_answer(raw, CONFIG.fallback_answer, m)
    finally:
        gigachat_delete_file_best_effort(file_id)

    STATE.answer_cache[cache_key] = answer
    return answer


def solve_with_github_vision(image_path: str, mode: str = "single") -> str:
    """GitHub Models: отправка скриншота напрямую как image_url (base64 data URL)."""
    m = normalize_capture_mode(mode)
    cache_key = f"github-img:{image_file_cache_key(image_path)}:{m}:{CONFIG.github_model}"
    if cache_key in STATE.answer_cache:
        return STATE.answer_cache[cache_key]
    raw = github_models_send_chat_completions(github_models_vision_payload(image_path, m))
    if not raw:
        if STATE.github_last_http_status == 429:
            print("⚠️ После 429 второй запрос в GitHub Models отключён, чтобы не добивать лимит.")
            if CONFIG.gemini_api_key:
                print(f"↪️ Пробуем {model_label_for('gemini')} как запасной вариант.")
                extracted = extract_text_local_ocr(image_path)
                raw_gemini = (
                    gemini_send_chat_completions(gemini_payload(extracted, m))
                    if extracted
                    else ""
                )
                answer = normalize_answer(raw_gemini, CONFIG.fallback_answer, m)
                STATE.answer_cache[cache_key] = answer
                return answer
            answer = CONFIG.fallback_answer
            STATE.answer_cache[cache_key] = answer
            return answer
        # Когда vision endpoint перегружен/timeout, мягко падаем на OCR+текст, чтобы не терять ответ.
        extracted = extract_text_local_ocr(image_path)
        if extracted:
            print("↪️ GitHub Models (картинка) не ответил — fallback на OCR + текстовый запрос.")
            answer = solve_with_gigachat(extracted, m)
            STATE.answer_cache[cache_key] = answer
            return answer
    answer = normalize_answer(raw, CONFIG.fallback_answer, m)
    STATE.answer_cache[cache_key] = answer
    return answer


def solve_multi_equals_vision(image_path: str, mode: str = "multi") -> str:
    """Клавиша '=': скрин без OCR — Gemini vision → GitHub vision → GigaChat vision → OCR+текст."""
    m = normalize_capture_mode(mode)
    fb = CONFIG.fallback_answer
    cache_key = (
        f"multi-eq-img:{image_file_cache_key(image_path)}:{m}:"
        f"{CONFIG.gemini_model}:{CONFIG.github_model}"
    )
    if cache_key in STATE.answer_cache:
        STATE.last_answer_source = "кэш (=, скрин)"
        return STATE.answer_cache[cache_key]

    if CONFIG.gemini_api_key:
        raw_g = gemini_send_chat_completions(gemini_vision_payload(image_path, m))
        if raw_g:
            ans = normalize_answer(raw_g, fb, m)
            if compact_spaces(ans) and ans != fb:
                STATE.last_answer_source = f"Gemini ({CONFIG.gemini_model}), скрин"
                print(f"📎 Ответ от: {STATE.last_answer_source}")
                STATE.answer_cache[cache_key] = ans
                return ans
        print("↪️ Gemini (скрин), режим '=': пробуем GitHub Models...")

    if CONFIG.github_token:
        raw = github_models_send_chat_completions(github_models_vision_payload(image_path, m))
        if raw:
            ans = normalize_answer(raw, fb, m)
            if compact_spaces(ans) and ans != fb:
                STATE.last_answer_source = f"GitHub Models ({CONFIG.github_model}), скрин"
                print(f"📎 Ответ от: {STATE.last_answer_source}")
                STATE.answer_cache[cache_key] = ans
                return ans
        if STATE.github_last_http_status == 429:
            print("⚠️ GitHub Models 429 — режим '=': переходим к GigaChat vision.")
        else:
            print("↪️ GitHub Models (скрин) не ответил — режим '=': пробуем GigaChat...")

    if CONFIG.gigachat_credentials or CONFIG.gigachat_api_key:
        ans = solve_with_gigachat_vision(image_path, m)
        if compact_spaces(ans) and ans != fb:
            STATE.last_answer_source = f"GigaChat ({CONFIG.gigachat_model}), скрин"
            print(f"📎 Ответ от: {STATE.last_answer_source}")
            STATE.answer_cache[cache_key] = ans
            return ans

    extracted = extract_text_local_ocr(image_path)
    if extracted:
        ans = solve_general_multi_text_chain(extracted, m)
        STATE.answer_cache[cache_key] = ans
        return ans

    STATE.last_answer_source = ""
    STATE.answer_cache[cache_key] = fb
    return fb


def solve_with_gigachat_vision_ocr_hybrid(ocr_text: str, image_path: str, mode: str) -> str:
    """USE_LOCAL_OCR + геометрия: тот же скрин в GigaChat вместе с OCR-текстом (модель смотрит на рисунок)."""
    m = normalize_capture_mode(mode)
    cache_key = f"hybrid:{text_cache_key(ocr_text, m)}:{image_file_cache_key(image_path)}"
    if cache_key in STATE.answer_cache:
        return STATE.answer_cache[cache_key]

    file_id = upload_screen_to_gigachat(image_path)
    if not file_id:
        print("⚠️ Не удалось загрузить скрин для геометрии — ответ по одному OCR-тексту.")
        return solve_with_gigachat(ocr_text, m)

    answer = CONFIG.fallback_answer
    try:
        raw = gigachat_send_chat_completions(
            gigachat_payload_with_image_and_ocr(ocr_text, file_id, m)
        )
        answer = normalize_answer(raw, CONFIG.fallback_answer, m)
    finally:
        gigachat_delete_file_best_effort(file_id)

    STATE.answer_cache[cache_key] = answer
    return answer


def check_provider() -> Optional[str]:
    if using_github_models():
        if not CONFIG.github_token:
            return "Не задан GITHUB_TOKEN."
        return None
    if using_gemini():
        if not CONFIG.gemini_api_key:
            return "Не задан GEMINI_API_KEY."
        return None
    if using_deepseek():
        if not CONFIG.deepseek_api_key:
            return "Не задан DEEPSEEK_API_KEY."
        return None
    if not CONFIG.gigachat_credentials and not CONFIG.gigachat_api_key:
        return "Не задан GIGACHAT_CREDENTIALS (или GIGACHAT_API_KEY как fallback)."
    return None


def print_stage_times(
    t_capture: float,
    t_prep: float,
    t_ai: float,
    t_total: float,
    prep_label: str = "OCR",
) -> None:
    print(
        "⏱ Время: "
        f"скрин {t_capture:.2f}s | "
        f"{prep_label} {t_prep:.2f}s | "
        f"GigaChat {t_ai:.2f}s | "
        f"итого {t_total:.2f}s"
    )


def cleanup_temp_file(path: str) -> None:
    if path and os.path.exists(path):
        try:
            os.unlink(path)
        except Exception:
            pass


def capture_and_answer(capture_mode: str = "single") -> None:
    if STATE.is_processing:
        return

    mode = normalize_capture_mode(capture_mode)

    with STATE.lock:
        if STATE.is_processing:
            return
        STATE.is_processing = True

    image_path = ""
    t_started = time.perf_counter()
    t_capture = 0.0
    t_ocr = 0.0
    t_ai = 0.0
    answer = CONFIG.fallback_answer
    STATE.last_answer_source = ""

    try:
        print("\n" + "=" * 56)
        if mode == "multi_mcq":
            print(
                "⌨  Режим: клавиша - → задание с **несколькими верными вариантами** (>1), Gemini с расширенным лимитом ответа"
            )
        elif mode == "multi":
            print("⌨  Режим: клавиша = → общеобразовательные задания (НЕ математика)")
        else:
            print("⌨  Режим: Enter → математика (алгебра/геометрия/вычисления)")
        print(f"🤖 Модель: {provider_name()} / {current_model_name()}")
        print("📸 Скриншот...")
        t0 = time.perf_counter()
        image_path = capture_screen_to_file()
        t_capture = time.perf_counter() - t0

        if CONFIG.use_local_ocr:
            print(f"🔎 OCR (локально, затем запрос к {provider_name()})...")
            t1 = time.perf_counter()
            extracted_text = extract_text_local_ocr(image_path)
            t_prep = time.perf_counter() - t1
            print("📝 Текст после OCR:")
            print("-" * 56)
            print(extracted_text if extracted_text else "(OCR не распознал текст)")
            print("-" * 56)

            if not extracted_text:
                if mode == "single" and CONFIG.wolfram_app_id:
                    print("↪️ OCR пустой — пробуем собрать WA query напрямую по изображению...")
                    t_wa = time.perf_counter()
                    wa_from_image = extract_math_query_from_image_with_ai(image_path, mode)
                    if wa_from_image:
                        print(f"   WA query (image): {wa_from_image}")
                        wa_answer = normalize_answer(
                            wolfram_query_result(wa_from_image, force=True),
                            "",
                        )
                        t_ai = time.perf_counter() - t_wa
                        if wa_answer:
                            answer = wa_answer
                            total = time.perf_counter() - t_started
                            print("🧮 WolframAlpha: решено по image→WA (OCR пустой).")
                            print(f"✅ Ответ: {answer}")
                            print_stage_times(t_capture, t_prep, t_ai, total, prep_label="image→WA")
                            print("=" * 56)
                            return
                        reason = compact_spaces(STATE.wolfram_last_error) or "причина не указана"
                        print(f"↪️ WolframAlpha не дал ответ ({reason}).")
                answer = CONFIG.fallback_answer
            elif mode == "single" and CONFIG.wolfram_app_id:
                # Enter = математика: сначала строго WolframAlpha.
                t_wa = time.perf_counter()
                wa_task = extract_math_query_with_ai(extracted_text, mode)
                if (not wa_task) and image_path:
                    wa_task = extract_math_query_from_image_with_ai(image_path, mode)
                print(f"   WA query: {wa_task or prepare_wolfram_query(extracted_text)}")
                wa_answer = normalize_answer(
                    wolfram_query_result(wa_task or extracted_text, force=True),
                    "",
                )
                t_ai = time.perf_counter() - t_wa
                if wa_answer:
                    answer = wa_answer
                    total = time.perf_counter() - t_started
                    print("🧮 WolframAlpha: решено в приоритетном математическом режиме (Enter).")
                    print(f"✅ Ответ: {answer}")
                    print_stage_times(t_capture, t_prep, t_ai, total, prep_label="OCR→WA")
                    print("=" * 56)
                    return
                reason = compact_spaces(STATE.wolfram_last_error) or "причина не указана"
                print(f"   WA query: {wa_task or prepare_wolfram_query(extracted_text)}")
                print(
                    f"↪️ WolframAlpha не дал ответ ({reason}) — пробуем {model_label_for(CONFIG.ai_provider)}."
                )
                t2 = time.perf_counter()
                answer = solve_with_gigachat(extracted_text, mode)
                t_ai = time.perf_counter() - t2
            elif looks_like_geometry_task(extracted_text) and not using_text_only_provider():
                print("📐 Похоже на геометрию/чертёж — передаём в GigaChat и **текст OCR**, и **скрин** (vision)...")
                t2 = time.perf_counter()
                answer = solve_with_gigachat_vision_ocr_hybrid(extracted_text, image_path, mode)
                t_ai = time.perf_counter() - t2
            elif mode == "multi" and (
                CONFIG.gemini_api_key
                or CONFIG.github_token
                or CONFIG.gigachat_credentials
                or CONFIG.gigachat_api_key
            ):
                print("🧠 Режим '=': Gemini → GitHub → GigaChat по тексту OCR...")
                t2 = time.perf_counter()
                answer = solve_general_multi_text_chain(extracted_text, mode)
                t_ai = time.perf_counter() - t2
            else:
                print(f"🧠 {provider_name()} решает по тексту...")
                t2 = time.perf_counter()
                answer = solve_with_gigachat(extracted_text, mode)
                t_ai = time.perf_counter() - t2
            total = time.perf_counter() - t_started
            print(f"✅ Ответ: {answer}")
            print_stage_times(t_capture, t_prep, t_ai, total, prep_label="OCR")
        else:
            wolfram_answer = ""
            if mode == "single" and CONFIG.wolfram_app_id:
                # Даже при vision-режиме даём шанс Wolfram через OCR-текст (математика по Enter).
                t_pre = time.perf_counter()
                ocr_for_wolfram = extract_text_local_ocr(image_path)
                t_ocr = time.perf_counter() - t_pre
                if ocr_for_wolfram:
                    t_wa = time.perf_counter()
                    wa_task = extract_math_query_with_ai(ocr_for_wolfram, mode)
                    wa_from_image = extract_math_query_from_image_with_ai(image_path, mode)
                    if wa_from_image:
                        wa_task = wa_from_image
                    print(f"   WA query: {wa_task or prepare_wolfram_query(ocr_for_wolfram)}")
                    wolfram_answer = normalize_answer(
                        wolfram_query_result(wa_task or ocr_for_wolfram, force=True),
                        "",
                    )
                    t_ai = time.perf_counter() - t_wa
                    if wolfram_answer:
                        answer = wolfram_answer
                        total = time.perf_counter() - t_started
                        print("🧮 WolframAlpha: решено через OCR + WA (мат. режим Enter).")
                        print(f"✅ Ответ: {answer}")
                        print_stage_times(t_capture, t_ocr, t_ai, total, prep_label="OCR→WA")
                    else:
                        reason = compact_spaces(STATE.wolfram_last_error) or "причина не указана"
                        print(f"   WA query: {wa_task or prepare_wolfram_query(ocr_for_wolfram)}")
                        print(
                            f"↪️ WolframAlpha не дал ответ ({reason}) — пробуем {model_label_for(CONFIG.ai_provider)}."
                        )
                else:
                    wa_from_image = extract_math_query_from_image_with_ai(image_path, mode)
                    if wa_from_image:
                        t_wa = time.perf_counter()
                        print(f"   WA query (image): {wa_from_image}")
                        wolfram_answer = normalize_answer(
                            wolfram_query_result(wa_from_image, force=True),
                            "",
                        )
                        t_ai = time.perf_counter() - t_wa
                        if wolfram_answer:
                            answer = wolfram_answer
                            total = time.perf_counter() - t_started
                            print("🧮 WolframAlpha: решено через image→WA (OCR пустой).")
                            print(f"✅ Ответ: {answer}")
                            print_stage_times(t_capture, t_ocr, t_ai, total, prep_label="image→WA")
                        else:
                            reason = compact_spaces(STATE.wolfram_last_error) or "причина не указана"
                            print(
                                f"↪️ OCR пустой, image→WA не дал ответ ({reason}) — "
                                f"пробуем {model_label_for(CONFIG.ai_provider)}."
                            )
                    else:
                        print(f"↪️ OCR для Wolfram пустой — пробуем {model_label_for(CONFIG.ai_provider)}.")

            if using_text_only_provider() and not wolfram_answer:
                print(f"🔁 AI_PROVIDER={CONFIG.ai_provider}: vision-режим недоступен, делаем OCR и отправляем текст в {provider_name()}...")
                t1 = time.perf_counter()
                extracted_text = extract_text_local_ocr(image_path)
                t_prep = time.perf_counter() - t1
                t2 = time.perf_counter()
                answer = solve_with_gigachat(extracted_text, mode) if extracted_text else CONFIG.fallback_answer
                t_ai = time.perf_counter() - t2
                total = time.perf_counter() - t_started
                print(f"✅ Ответ: {answer}")
                print_stage_times(t_capture, t_prep, t_ai, total, prep_label="OCR")
            elif mode == "multi" and (
                CONFIG.gemini_api_key
                or CONFIG.github_token
                or CONFIG.gigachat_credentials
                or CONFIG.gigachat_api_key
            ):
                if not wolfram_answer:
                    print("🖼 Режим '=': Gemini → GitHub → GigaChat (скрин без OCR)...")
                    t1 = time.perf_counter()
                    answer = solve_multi_equals_vision(image_path, mode)
                    t_ai = time.perf_counter() - t1
                    total = time.perf_counter() - t_started
                    print(f"✅ Ответ: {answer}")
                    print(
                        f"⏱ Время: скрин {t_capture:.2f}s | "
                        f"Gemini→GitHub→GigaChat {t_ai:.2f}s (image) | итого {total:.2f}s"
                    )
            elif using_gemini():
                if not wolfram_answer:
                    print("🖼 Gemini: отправляем скриншот напрямую (без OCR)...")
                    t1 = time.perf_counter()
                    answer = solve_with_gemini_vision(image_path, mode)
                    t_ai = time.perf_counter() - t1
                    total = time.perf_counter() - t_started
                    print(f"✅ Ответ: {answer}")
                    print(
                        f"⏱ Время: скрин {t_capture:.2f}s | "
                        f"Gemini {t_ai:.2f}s (image + model) | итого {total:.2f}s"
                    )
            elif using_github_models():
                if not wolfram_answer:
                    print("🖼 GitHub Models: отправляем скриншот напрямую (без OCR)...")
                    t1 = time.perf_counter()
                    answer = solve_with_github_vision(image_path, mode)
                    t_ai = time.perf_counter() - t1
                    total = time.perf_counter() - t_started
                    print(f"✅ Ответ: {answer}")
                    print(
                        f"⏱ Время: скрин {t_capture:.2f}s | "
                        f"GitHub Models {t_ai:.2f}s (image + model) | итого {total:.2f}s"
                    )
            else:
                if not wolfram_answer:
                    print("🖼 GigaChat: скриншот (POST /files + chat), локальный OCR отключён...")
                    t1 = time.perf_counter()
                    answer = solve_with_gigachat_vision(image_path, mode)
                    t_ai = time.perf_counter() - t1
                    total = time.perf_counter() - t_started
                    print(f"✅ Ответ: {answer}")
                    print(
                        f"⏱ Время: скрин {t_capture:.2f}s | "
                        f"GigaChat {t_ai:.2f}s (загрузка + модель) | итого {total:.2f}s"
                    )
        print("=" * 56)

    except Exception as error:
        print(f"❌ Ошибка: {error}")
        answer = CONFIG.fallback_answer
    finally:
        cleanup_temp_file(image_path)
        try:
            speak_answer(answer)
        except Exception as error:
            print(f"⚠️ Ошибка озвучки: {error}")
            if platform.system() == "Darwin":
                try:
                    subprocess.run(
                        ["say", CONFIG.fallback_answer],
                        timeout=30,
                        check=False,
                    )
                except Exception:
                    pass
        STATE.is_processing = False
        STATE.last_answer = compact_spaces(answer) or CONFIG.fallback_answer


def start_capture_thread(override_mode: Optional[str] = None) -> None:
    if override_mode in ("single", "multi", "multi_mcq"):
        eff = override_mode
    else:
        eff = STATE.capture_mode_for_next_run
    STATE.capture_mode_for_next_run = "single"
    threading.Thread(target=capture_and_answer, args=(eff,), daemon=True).start()


_CTRL_KEYS = frozenset((keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r))


def _is_ctrl_key(key: object) -> bool:
    try:
        return key in _CTRL_KEYS
    except TypeError:
        return False


def _peek_text_for_overlay() -> str:
    """Только ответ (компактное окно по Ctrl). Источник модели — в консоли (строка 📎)."""
    try:
        raw = (STATE.last_answer or "").strip()
        if not raw:
            return "Пока нет ответа — Enter, = или -"
        return raw
    except Exception:
        return "—"


def _peek_label_font() -> tuple:
    if platform.system() == "Darwin":
        return ("Helvetica Neue", 22, "bold")
    return ("Arial", 20, "bold")


def _apply_no_activate_peek(tw) -> None:
    """Показать оверлей поверх окон, не отбирая фокус у Chrome и др. (macOS/Windows)."""
    import tkinter as tk

    try:
        tw.configure(takefocus=False)
    except tk.TclError:
        pass
    for child in tw.winfo_children():
        try:
            child.configure(takefocus=False)
        except tk.TclError:
            pass

    if platform.system() == "Darwin":
        # NSNonactivatingPanel-подобно: always-on-top, не становится key window — Chrome остаётся активным
        wpath = getattr(tw, "_w", str(tw))
        for cls, st in (("help", "none"), ("utility", "none")):
            try:
                tw.tk.call("::tk::unsupported::MacWindowStyle", "style", wpath, cls, st)
                break
            except tk.TclError:
                continue
        return

    if platform.system() == "Windows":
        try:
            import ctypes

            GWL_EXSTYLE = -20
            WS_EX_NOACTIVATE = 0x08000000
            hwnd = int(tw.winfo_id())
            gwl = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            ctypes.windll.user32.SetWindowLongW(
                hwnd, GWL_EXSTYLE, (gwl | WS_EX_NOACTIVATE) & 0xFFFFFFFF
            )
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return


def _apply_windows_peek_exclude_from_capture(tw) -> None:
    """Windows 10 (2004+): окно не попадает в большинство записей экрана (OBS Desktop Duplication, Xbox Game Bar …).

    Отключить: ASSISTANT_PEEK_VISIBLE_ON_RECORDING=1 (как на macOS для NSWindowSharingNone).
    На очень старых сборках Windows вызов может тихо не сработать."""
    if platform.system() != "Windows":
        return
    if env_bool("ASSISTANT_PEEK_VISIBLE_ON_RECORDING", False):
        return
    try:
        import ctypes
        from ctypes import wintypes

        hwnd_raw = int(tw.winfo_id())
        if not hwnd_raw:
            return
        WDA_EXCLUDEFROMCAPTURE = 0x00000011
        GA_ROOT = 2
        GA_ROOTOWNER = 3
        user32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
        user32.GetAncestor.restype = wintypes.HWND
        user32.SetWindowDisplayAffinity.argtypes = (wintypes.HWND, wintypes.DWORD)
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL

        hwnd_root = int(user32.GetAncestor(hwnd_raw, GA_ROOT) or 0)
        hwnd_owner = int(user32.GetAncestor(hwnd_raw, GA_ROOTOWNER) or 0)
        hwnd_candidates = []
        for h in (hwnd_raw, hwnd_root, hwnd_owner):
            if h and h not in hwnd_candidates:
                hwnd_candidates.append(h)

        ok = False
        last_err = 0
        for hwnd in hwnd_candidates:
            k32.SetLastError(0)
            ok = bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
            if not ok:
                last_err = int(k32.GetLastError() or 0)
            if ok:
                break
        if not ok:
            err = int(k32.GetLastError() or last_err or 0)
            if err:
                print(f"⚠️  SetWindowDisplayAffinity не применился (WinError {err})")
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def _make_ctrl_peek_overlay(root) -> tuple:
    # macOS + полноэкранный Chrome: NSPanel (AppKit) — не забирает key window у Chrome; Tk тут не подходит.
    if platform.system() == "Darwin":
        try:
            import AppKit  # type: ignore[import-not-found]  # noqa: F401
            from macos_nonactivating_peek import hide as _mac_peek_hide
            from macos_nonactivating_peek import show as _mac_peek_show

            def show() -> None:
                _mac_peek_show(_peek_text_for_overlay())

            return show, _mac_peek_hide
        except ImportError as err:
            print(
                "⚠️  Для подсказки по Ctrl без смены приложения: pip install pyobjc-framework-Cocoa\n"
                f"   ({err})"
            )
        except Exception as err:
            print(f"⚠️  Нативная панель macOS недоступна ({err!r}) — запасной Tk-оверлей")

    import tkinter as tk

    box: dict = {"win": None, "lbl": None, "capture_guard_after_id": None}

    def show() -> None:
        text = _peek_text_for_overlay()
        w = box["win"]
        try:
            w_ok = w is not None and w.winfo_exists()
        except tk.TclError:
            w_ok = False
        if not w_ok:
            w = tk.Toplevel(root)
            w.overrideredirect(True)
            w.attributes("-topmost", True)
            if platform.system() == "Windows":
                # Более прозрачное окно для локального просмотра.
                try:
                    w.attributes("-alpha", 0.20)
                except tk.TclError:
                    pass
            else:
                try:
                    w.attributes("-alpha", 0.10)
                except tk.TclError:
                    w.attributes("-alpha", 0.18)
            bg = "#0a0a0a"
            w.configure(bg=bg)
            lbl = tk.Label(
                w,
                text=text,
                font=_peek_label_font(),
                fg="#f2f2f2",
                bg=bg,
                justify="left",
                padx=22,
                pady=18,
            )
            lbl.pack(anchor="nw", fill="both", expand=True)
            _apply_no_activate_peek(w)
            box["win"] = w
            box["lbl"] = lbl
        else:
            box["lbl"].config(text=text)  # type: ignore[union-attr]
        w = box["win"]
        lbl = box["lbl"]
        sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
        ttxt = (text or "").strip()
        if len(ttxt) < 64 and "\n" not in ttxt:
            wl = min(max(72, (len(ttxt) + 1) * 8), min(820, sw - 32))
        else:
            wl = max(200, min(820, sw - 48))
        lbl.config(wraplength=wl)
        w.update_idletasks()
        tw = min(max(w.winfo_reqwidth() + 6, 72), 900)
        th = min(max(w.winfo_reqheight() + 6, 32), sh - 40)
        x = max(4, (sw - tw) // 2)
        # Tk: y от верхнего края — прижать к низу экрана, по центру
        y = max(8, sh - th - 28)
        w.geometry(f"{tw}x{th}+{x}+{y}")
        try:
            w.deiconify()
        except tk.TclError:
            return
        # На macOS lift() поднимает весь Python-процесс на передний план; оставляем только topmost.
        w.attributes("-topmost", True)
        if platform.system() != "Darwin":
            w.lift()
        if platform.system() == "Windows":
            _apply_windows_peek_exclude_from_capture(w)
            # На части систем/источников записи флаг может "теряться" после обновления окна.
            # Переустанавливаем его периодически, пока подсказка показана.
            aid = box.get("capture_guard_after_id")
            if aid is not None:
                try:
                    w.after_cancel(aid)
                except tk.TclError:
                    pass

            def _reapply_capture_guard() -> None:
                try:
                    if not w.winfo_exists():
                        return
                except tk.TclError:
                    return
                _apply_windows_peek_exclude_from_capture(w)
                box["capture_guard_after_id"] = w.after(350, _reapply_capture_guard)

            box["capture_guard_after_id"] = w.after(80, _reapply_capture_guard)

    def hide() -> None:
        w = box.get("win")
        if w is None:
            return
        try:
            if w.winfo_exists():
                aid = box.get("capture_guard_after_id")
                if aid is not None:
                    try:
                        w.after_cancel(aid)
                    except tk.TclError:
                        pass
                    box["capture_guard_after_id"] = None
                w.withdraw()
        except tk.TclError:
            pass

    return show, hide


def screen_capture_tool_process_likely_running() -> bool:
    """Эвристика по списку процессов (OBS, QuickTime, Zoom …). Не гарантирует, что запись реально идёт."""
    sys = platform.system()
    try:
        if sys == "Darwin":
            proc = subprocess.run(
                ["ps", "-ax", "-o", "args="],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            blob = (proc.stdout or "").lower()
        elif sys == "Windows":
            proc = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH", "/V"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            blob = (proc.stdout or "").lower()
        else:
            proc = subprocess.run(
                ["ps", "-eo", "args="],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            blob = (proc.stdout or "").lower()
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return False

    markers = (
        "obs.app/",
        "obs studio",
        "\\obs.exe",
        "obs.exe",
        "obs64.exe",
        "discord.exe",
        "\\discord\\",
        "teams.exe",
        "ms-teams",
        "telegram.exe",
        "skype.exe",
        "quicktime player",
        "screencaptureui",
        "zoom.us/",
        "zoom.exe",
        "loom.app/",
        "kap.app/",
        "screenflow",
        "mmhmm",
        "sharex",
        "xsplit",
        "bandicam",
        "snippingtool.exe",
        "gamebar.exe",
        "simplescreenrecorder",
        "kazam",
    )
    return any(m in blob for m in markers)


def peek_ctrl_overlay_should_show() -> bool:
    mode = (CONFIG.peek_overlay_mode or "auto").strip().lower()
    if mode == "hide":
        return False
    if mode == "show":
        return True
    # Windows: в auto показываем окно локально всегда; скрытие из записи/шеринга
    # обеспечивается через SetWindowDisplayAffinity в _apply_windows_peek_exclude_from_capture().
    if platform.system() == "Windows":
        return True
    return not screen_capture_tool_process_likely_running()


def start_ctrl_peek_listener(root, include_hotkeys: bool) -> None:
    show_peek_inner, hide_peek = _make_ctrl_peek_overlay(root)
    ctrl_held = False

    def show_peek() -> None:
        if not peek_ctrl_overlay_should_show():
            return
        show_peek_inner()

    def on_press(key) -> None:
        nonlocal ctrl_held
        if _is_ctrl_key(key) and not ctrl_held:
            ctrl_held = True
            root.after(0, show_peek)
        if not include_hotkeys:
            return
        try:
            if hasattr(key, "char") and key.char == "-":
                STATE.capture_mode_for_next_run = "multi_mcq"
                start_capture_thread()
            elif hasattr(key, "char") and key.char == "=":
                STATE.capture_mode_for_next_run = "multi"
                start_capture_thread()
            elif key == keyboard.Key.enter:
                STATE.capture_mode_for_next_run = "single"
                start_capture_thread()
            elif key == keyboard.Key.esc:
                print("👋 Выход")
                os._exit(0)
        except Exception:
            pass

    def on_release(key) -> None:
        nonlocal ctrl_held
        if not _is_ctrl_key(key):
            return
        ctrl_held = False
        root.after(0, hide_peek)

    def listener_main() -> None:
        with keyboard.Listener(on_press=on_press, on_release=on_release) as listener:
            listener.join()

    threading.Thread(target=listener_main, daemon=True, name="pynput-ctrl-peek").start()


def run_hotkey_mode() -> None:
    import tkinter as tk

    root = tk.Tk()
    root.withdraw()
    start_ctrl_peek_listener(root, include_hotkeys=True)
    print("Клавиши:  -  — несколько верных вариантов (>1);  =  — общеобразовательные;  Enter  — математика.")
    print("  Esc — выход, удерживайте Ctrl — подсказка. (отпустите Ctrl — она исчезнет)")
    root.mainloop()


def run_button_mode() -> None:
    import tkinter as tk

    root = tk.Tk()
    root.title("Учебный ассистент")
    root.geometry("320x220")
    root.attributes("-topmost", True)

    if CONFIG.use_local_ocr or using_text_only_provider():
        _flow = f"Скрин -> Tesseract -> {provider_name()}"
    elif using_gemini():
        _flow = "Скрин -> Gemini (картинка)"
    elif using_github_models():
        _flow = "Скрин -> GitHub Models (картинка)"
    else:
        _flow = "Скрин -> GigaChat (фото)"
    tk.Label(root, text=_flow, font=("Arial", 14, "bold")).pack(pady=16)
    tk.Label(root, text="Нажмите кнопку\nУдерж. Ctrl — подсказка", font=("Arial", 11)).pack(pady=8)

    tk.Button(
        root,
        text="📸 Получить ответ",
        command=lambda: start_capture_thread("single"),
        font=("Arial", 13, "bold"),
        bg="#3f8f52",
        fg="white",
        padx=14,
        pady=8,
    ).pack(pady=12)

    start_ctrl_peek_listener(root, include_hotkeys=False)
    root.bind("<Return>", lambda _: start_capture_thread("single"))
    root.mainloop()


def print_banner() -> None:
    print("=" * 64)
    print(f"🎓 Учебный ассистент ({provider_name()})")
    if CONFIG.use_local_ocr:
        print(f"   Скриншот -> Tesseract -> текст -> {provider_name()} -> озвучка")
    else:
        if using_text_only_provider():
            print(f"   Скриншот -> OCR -> {provider_name()} (текст) -> озвучка")
        elif using_gemini():
            print("   Скриншот -> Gemini (картинка) -> озвучка  |  USE_LOCAL_OCR=1 — текст через OCR")
        elif using_github_models():
            print("   Скриншот -> GitHub Models (картинка) -> озвучка  |  USE_LOCAL_OCR=1 — текст через OCR")
        else:
            print("   Скриншот -> GigaChat (картинка) -> озвучка  |  USE_LOCAL_OCR=1 — только текст с OCR")
    pom = (CONFIG.peek_overlay_mode or "auto").lower()
    if pom == "hide":
        print("   Ctrl-подсказка: оверлей выключен (ASSISTANT_PEEK_OVERLAY=hide) — ответ в терминале и озвучка.")
    elif pom == "show":
        print("   Удерживайте Ctrl — подсказка с ответом (на macOS — AppKit-панель). ASSISTANT_PEEK_OVERLAY=show.")
    else:
        if platform.system() == "Windows":
            print(
                "   Ctrl-подсказка: в режиме auto окно показывается локально; "
                "для записи/демонстрации применяется скрытие окна (DisplayAffinity)."
            )
        else:
            print(
                "   Ctrl-подсказка: по умолчанию скрыта, если запущены OBS / Discord / Teams / Zoom и др. "
                "(режим auto). Задайте ASSISTANT_PEEK_OVERLAY=show или hide при необходимости."
            )
    print("   - — «несколько верных» (>1); = — общеобраз.; Enter — математика / один ответ.")
    print("=" * 64)
    if CONFIG.use_local_ocr or using_text_only_provider() or using_github_models() or using_gemini():
        if using_deepseek():
            print(f"✅ DeepSeek модель: {CONFIG.deepseek_model}")
            print(f"✅ DeepSeek API base: {CONFIG.deepseek_base_url}")
        elif using_github_models():
            print(f"✅ GitHub Models модель: {CONFIG.github_model}")
            print(f"✅ GitHub Models API base: {CONFIG.github_base_url}")
        elif using_gemini():
            print(f"✅ Gemini модель: {CONFIG.gemini_model}")
            print(f"✅ Gemini API base: {CONFIG.gemini_base_url}")
        else:
            print(f"✅ GigaChat модель: {CONFIG.gigachat_model}")
    else:
        vm = gigachat_model_for_vision()
        print(f"✅ GigaChat модель (картинки): {vm}")
        if (CONFIG.gigachat_vision_model or "").strip() == "":
            print("   (GIGACHAT_VISION_MODEL не задан — по умолчанию GigaChat-2-Pro; смена: GIGACHAT_VISION_MODEL=GigaChat-2-Max и т.д.)")
    if using_text_only_provider() or using_github_models() or using_gemini():
        print("✅ Auth mode: api_key")
    else:
        print(f"✅ API base: {CONFIG.gigachat_base_url}")
        print(f"✅ Auth mode: {'credentials' if CONFIG.gigachat_credentials else 'api_key'}")
    if using_github_models():
        print(f"✅ Timeout (GitHub): {CONFIG.github_timeout_s}s, retries: {CONFIG.github_retries}")
    elif using_gemini():
        print(f"✅ Timeout (Gemini): {CONFIG.gemini_timeout_s}s, retries: {CONFIG.gemini_retries}")
        if gemini_socks_proxy_configured():
            print("✅ Gemini proxies: SOCKS5 (GEMINI_SOCKS5_PROXY)")
        elif CONFIG.gemini_http_proxy or CONFIG.gemini_https_proxy:
            print("✅ Gemini proxies: HTTP(S) (GEMINI_HTTP(S)_PROXY)")
        else:
            print("✅ Gemini proxies: none (используются системные/AVO)")
    else:
        print(f"✅ Timeout: {CONFIG.request_timeout_s}s")
    print(f"✅ SSL verify: {'on' if CONFIG.verify_ssl else 'off'}")
    if CONFIG.ca_bundle:
        print(f"✅ CA bundle: {CONFIG.ca_bundle}")
    if CONFIG.wolfram_app_id:
        print(f"✅ WolframAlpha: on (timeout {CONFIG.wolfram_timeout_s}s, math Enter mode)")
    else:
        print("✅ WolframAlpha: off")
    if CONFIG.use_local_ocr or using_text_only_provider():
        print(f"✅ USE_LOCAL_OCR: скрин -> Tesseract, затем текст в {provider_name()}")
        if not using_text_only_provider():
            print("   Геометрия/чертёж (по ключевым словам в OCR) — тот же скрин + vision (GIGACHAT_VISION_MODEL).")
        print(f"✅ OCR срез сверху: {CONFIG.ocr_top_crop_px}px")
        print(f"✅ Tesseract lang: {CONFIG.tesseract_ocr_lang} (см. TESSERACT_OCR_LANG)")
        print(f"✅ Лимит OCR текста: {CONFIG.max_ocr_chars} символов")
    elif using_gemini():
        print("✅ USE_LOCAL_OCR=0: снимок отсылается в Gemini как inline_data (base64)")
    elif using_github_models():
        print("✅ USE_LOCAL_OCR=0: снимок отсылается в GitHub Models как image_url (base64)")
    else:
        print("✅ USE_LOCAL_OCR=0: снимок отсылается в GigaChat как изображение (см. GIGACHAT_VISION_MODEL)")
    warn_gemini_socks_dependency()
    print(f"✅ Fallback ответ: {CONFIG.fallback_answer}")
    _peek_mode_label = {
        "hide": "без окна",
        "show": "окно всегда",
        "auto": "Windows: окно локально всегда (скрывается из захвата), другие ОС: авто-детект рекордеров",
    }.get(
        CONFIG.peek_overlay_mode, CONFIG.peek_overlay_mode
    )
    print(f"✅ Ctrl-оверлей: {CONFIG.peek_overlay_mode} ({_peek_mode_label}), переменная ASSISTANT_PEEK_OVERLAY")


def main() -> None:
    print_banner()

    issue = check_provider()
    if issue:
        print(f"❌ {issue}")
        return

    if CONFIG.use_local_ocr or using_text_only_provider():
        print("Кэш и запросы:")
        print("  1) OCR — локально (0 сетевых вызовов для распознавания)")
        print(f"  2) На задание — 1 запрос в {provider_name()} (текст)")
        print("  3) Повторы одного и того же текста — из кэша")
    elif using_gemini():
        print("Кэш и запросы:")
        print("  1) На задание — 1 запрос в Gemini (картинка)")
        print("  2) Повтор одного и того же файла (по хэшу) — ответ из кэша")
    elif using_github_models():
        print("Кэш и запросы:")
        print("  1) На задание — 1 запрос в GitHub Models (картинка)")
        print("  2) Повтор одного и того же файла (по хэшу) — ответ из кэша")
    else:
        print("Кэш и запросы:")
        print("  1) Загрузка скриншота (POST /files) + 1 чат (картинка)")
        print("  2) Повтор одного и того же файла (по хэшу) — ответ из кэша")

    if CONFIG.use_button_mode:
        run_button_mode()
        return

    try:
        run_hotkey_mode()
    except Exception as error:
        print("⚠️ Глобальные клавиши недоступны, перехожу в режим кнопки.")
        print(f"Причина: {error}")
        run_button_mode()


if __name__ == "__main__":
    main()