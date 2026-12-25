"""
翻譯服務封裝模組 (translator.py)
整合 DeepL 官方 SDK 與 Google Translate (免金鑰 Web 翻譯模式)，
提供統一的多引擎翻譯介面、語言代碼適配、額度統計、安全保護與長文切分。
"""

import html
import time
import logging
from typing import Optional, Tuple, List, Set
import requests
import deepl
from config_manager import Config

logger = logging.getLogger(__name__)

# DeepL 官方支援的目標語言代碼 (離線或未初始化時的備援清單)
FALLBACK_DEEPL_TARGET_LANGS: Set[str] = {
    "AR", "BG", "CS", "DA", "DE", "EL", "EN", "EN-GB", "EN-US",
    "ES", "ES-419", "ET", "FI", "FR", "HE", "HU", "ID", "IT",
    "JA", "KO", "LT", "LV", "NB", "NL", "PL", "PT", "PT-BR",
    "PT-PT", "RO", "RU", "SK", "SL", "SV", "TH", "TR", "UK",
    "VI", "ZH", "ZH-HANS", "ZH-HANT",
}


class DeepLTranslator:
    """DeepL 翻譯器封裝"""
    def __init__(self, config: Config):
        self.config = config
        self.cached_count: int = 0
        self.cached_limit: int = 500000
        self.last_usage_sync: float = 0.0
        self.sync_interval: float = 60.0  # 每 60 秒同步一次官方 API 最新用量
        self._cached_target_langs: Optional[Set[str]] = None
        self._target_langs_sync_time: float = 0.0
        self.is_ready: bool = False
        self._init_translator()

    def _init_translator(self):
        """初始化 DeepL Translator 實例"""
        if not self.config.deepl_api_key:
            logger.warning("未設定 DeepL API Key，DeepL 引擎暫不可用。")
            return

        kwargs = {}
        if self.config.deepl_server_url:
            kwargs["server_url"] = self.config.deepl_server_url

        try:
            self.translator = deepl.Translator(
                auth_key=self.config.deepl_api_key,
                **kwargs
            )
            self.is_ready = True
            logger.info("DeepL Translator 實例初始化成功。")
            # 啟動時先同步一次用量
            self.sync_usage(force=True)
        except Exception as e:
            logger.error(f"初始化 DeepL Translator 失敗: {e}")
            self.is_ready = False

    def get_supported_target_langs(self) -> Set[str]:
        """取得 DeepL 支援的目標語言代碼集合 (優先從官方 API 取得並快取 1 小時)"""
        now = time.time()
        if self._cached_target_langs and (now - self._target_langs_sync_time < 3600):
            return self._cached_target_langs

        if self.is_ready:
            try:
                langs = self.translator.get_target_languages()
                codes = {lang.code.upper() for lang in langs if getattr(lang, "code", None)}
                if codes:
                    self._cached_target_langs = codes
                    self._target_langs_sync_time = now
                    return codes
            except Exception as e:
                logger.warning(f"從 DeepL API 取得目標語言清單失敗，改用內建清單: {e}")

        return FALLBACK_DEEPL_TARGET_LANGS

    def sync_usage(self, force: bool = False):
        """與 DeepL 官方伺服器同步目前帳單週期的使用量 (此 API 完全免費不扣字數)"""
        if not self.is_ready:
            return

        now = time.time()
        if not force and (now - self.last_usage_sync < self.sync_interval):
            return

        try:
            usage = self.translator.get_usage()
            if usage.character:
                self.cached_count = usage.character.count
                if usage.character.limit:
                    self.cached_limit = usage.character.limit
            self.last_usage_sync = now
            logger.debug(f"已同步 DeepL 用量: {self.cached_count}/{self.cached_limit}")
        except Exception as e:
            logger.warning(f"同步 DeepL 用量時發生警告: {e}")

    def check_quota(self, text_len: int) -> Tuple[bool, Optional[str], Optional[str]]:
        """
        檢查額度是否允許本次翻譯。
        回傳: (是否允許翻譯, 停止原因訊息, 預警提示文字)
        """
        if not self.is_ready:
            return False, "❌ DeepL 引擎未就緒，請檢查 config.ini 中的 API Key 設定。", None

        # 定期同步官方最新數據
        self.sync_usage()

        # 1. 檢查是否超出使用者設定的每月安全上限
        if self.config.monthly_limit > 0:
            effective_limit = self.config.monthly_limit
            if (self.cached_count + text_len) > effective_limit:
                reason = (
                    f"🛑 **已觸發每月安全上限保護，暫停 DeepL 翻譯！**\n\n"
                    f"• 當前已使用：`{self.cached_count:,}` 字\n"
                    f"• 本次欲翻譯：`{text_len:,}` 字\n"
                    f"• 安全停止線：`{effective_limit:,}` 字\n"
                    f"• 官方總上限：`{self.cached_limit:,}` 字\n\n"
                    f"💡 為保留字數緩衝，系統已自動攔截請求。\n"
                    f"如需繼續翻譯，可輸入 /engine 切換為 **Google 翻譯**，或在伺服器 `config.ini` 調高 `monthly_limit` 並重啟服務。"
                )
                return False, reason, None

        # 2. 檢查官方硬性上限
        if self.cached_limit and (self.cached_count + text_len) > self.cached_limit:
            reason = (
                f"⚠️ **DeepL 官方每月額度已耗盡！**\n"
                f"• 已使用：`{self.cached_count:,}` / `{self.cached_limit:,}` 字\n\n"
                f"請輸入 /engine 切換至 **Google 翻譯** 繼續使用，或等待下個帳單週期自動重置。"
            )
            return False, reason, None

        # 3. 檢查預警提醒
        warning_note = None
        if self.config.warning_percent > 0 and self.cached_limit:
            pct = (self.cached_count / self.cached_limit) * 100
            if pct >= self.config.warning_percent:
                warning_note = f"⚠️ [DeepL 用量提醒：已達 {pct:.1f}% ({self.cached_count:,}/{self.cached_limit:,} 字)]"

        return True, None, warning_note

    def translate(self, text: str) -> Tuple[str, Optional[str]]:
        """
        翻譯文字。
        回傳: (翻譯後的文字, 偵測到的來源語言代碼)
        """
        if not text or not text.strip():
            return "", None

        if not self.is_ready:
            raise RuntimeError("DeepL 引擎未就緒，請檢查 config.ini")

        # 呼叫 DeepL API 進行翻譯
        result = self.translator.translate_text(
            text=text,
            source_lang=self.config.source_lang,
            target_lang=self.config.target_lang
        )

        detected_source_lang = result.detected_source_lang
        translated_text = result.text

        # 成功翻譯後，本地累加字數快取，保證高頻訊息時保護依然即時精確
        self.cached_count += len(text)

        return translated_text, detected_source_lang

    def get_usage(self, force_refresh: bool = True) -> str:
        """
        查詢 DeepL API 目前的額度使用情況與保護狀態
        """
        if not self.is_ready:
            return "❌ DeepL 未啟用或 API Key 未設定。"

        try:
            if force_refresh:
                self.sync_usage(force=True)

            limit_str = f"`{self.cached_limit:,}` 字" if self.cached_limit else "無上限"
            pct = (self.cached_count / self.cached_limit) * 100 if self.cached_limit else 0

            safe_limit_info = ""
            if self.config.monthly_limit > 0:
                remaining_safe = max(0, self.config.monthly_limit - self.cached_count)
                safe_limit_info = (
                    f"• 安全上限門檻：`{self.config.monthly_limit:,}` 字\n"
                    f"• 剩餘安全額度：`{remaining_safe:,}` 字\n"
                )

            return (
                f"💎 **DeepL 翻譯用量與狀態**\n"
                f"• 當月已使用：`{self.cached_count:,}` 字\n"
                f"• 官方總額度：{limit_str}\n"
                f"• 目前使用率：`{pct:.2f}%`\n"
                f"{safe_limit_info}"
                f"ℹ️ *DeepL 額度由官方每月週期自動重置*"
            )
        except deepl.AuthorizationException:
            return "❌ DeepL API Key 無效，請檢查 config.ini 設定。"
        except Exception as e:
            logger.error(f"查詢 DeepL 用量失敗: {e}")
            return f"❌ 查詢 DeepL 額度失敗: {str(e)}"

    def validate_target_lang(self, raw_lang: str) -> Tuple[bool, str]:
        """
        驗證並標準化使用者輸入的 DeepL 目標語言標籤。
        回傳: (是否有效, 標準化後的語言代碼)
        """
        if not raw_lang or not raw_lang.strip():
            return False, ""
        normalized = Config.normalize_target_lang(raw_lang)
        supported = self.deepl.get_supported_target_langs()
        # 允許標準化的代碼或相容別名 (如 EN / PT)
        if normalized in supported or normalized in FALLBACK_DEEPL_TARGET_LANGS:
            return True, normalized
        return False, normalized

    @staticmethod
    def split_message(text: str, max_length: int = 4000) -> List[str]:
        """
        將超出 Telegram 限制 (4096 字元) 的訊息分段切分
        以換行符號為優先斷點，避免截斷句子
        """
        if len(text) <= max_length:
            return [text]

        chunks = []
        current_chunk = []
        current_len = 0

        lines = text.split("\n")
        for line in lines:
            line_len = len(line) + 1  # 包含 \n
            if current_len + line_len > max_length:
                if current_chunk:
                    chunks.append("\n".join(current_chunk))
                    current_chunk = []
                    current_len = 0

                # 若單行即超過 max_length，則進行強制硬切
                while len(line) > max_length:
                    chunks.append(line[:max_length])
                    line = line[max_length:]

                if line:
                    current_chunk.append(line)
                    current_len = len(line) + 1
            else:
                current_chunk.append(line)
                current_len += line_len

        if current_chunk:
            chunks.append("\n".join(current_chunk))

        return chunks


class GoogleTranslator:
    """
    Google 翻譯器封裝 (免金鑰 Web 翻譯模式)
    完全免費、免綁信用卡、免申請金鑰，開箱即用
    """
    def __init__(self, config: Config):
        self.config = config
        self.cached_count: int = 0
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        })
        logger.info("Google Translator 初始化完成 (免金鑰 Web 翻譯模式)。")

    @staticmethod
    def to_google_target_lang(lang: str) -> str:
        """轉換為 Google 翻譯相容的目標語言代碼"""
        t = (lang or "ZH-HANT").strip().upper()
        if t in ("ZH-HANT", "ZH-TW", "ZH-HK"):
            return "zh-TW"
        if t in ("ZH-HANS", "ZH-CN", "ZH"):
            return "zh-CN"
        if t.startswith("EN"):
            return "en"
        return t.lower()

    @staticmethod
    def to_google_source_lang(lang: Optional[str]) -> Optional[str]:
        """轉換為 Google 翻譯相容的源語言代碼 (None 表示 auto)"""
        if not lang or lang.strip().upper() in ("AUTO", "NONE", ""):
            return None
        s = lang.strip().upper()
        if s in ("ZH-HANT", "ZH-TW", "ZH-HK"):
            return "zh-TW"
        if s in ("ZH-HANS", "ZH-CN", "ZH"):
            return "zh-CN"
        if s.startswith("EN"):
            return "en"
        return s.lower()

    def translate(self, text: str) -> Tuple[str, Optional[str]]:
        """執行 Google 免金鑰 Web 翻譯"""
        if not text or not text.strip():
            return "", None

        url = "https://translate.googleapis.com/translate_a/single"
        target = self.to_google_target_lang(self.config.target_lang)
        source = self.to_google_source_lang(self.config.source_lang) or "auto"

        last_error = None
        # 依序使用穩定度最高的 client 進行容錯嘗試
        for client_name in ("dict-chrome-ex", "gtx"):
            params = {
                "client": client_name,
                "sl": source,
                "tl": target,
                "dt": "t"
            }
            data = {"q": text}

            try:
                resp = self.session.post(url, params=params, data=data, timeout=15)
                if resp.status_code == 200:
                    res = resp.json()
                    if res and res[0]:
                        translated = html.unescape("".join([chunk[0] for chunk in res[0] if chunk and chunk[0]]))
                        detected = res[2] if len(res) > 2 and res[2] else None
                        self.cached_count += len(text)
                        return translated, (detected.upper() if detected else None)
                last_error = f"HTTP {resp.status_code}"
            except Exception as e:
                last_error = str(e)
                continue

        raise RuntimeError(f"Google 翻譯 Web 服務暫時無法連線 ({last_error})")

    def check_quota(self, text_len: int) -> Tuple[bool, Optional[str], Optional[str]]:
        """檢查 Google 翻譯是否允許翻譯 (支援與 config.ini 安全線整合)"""
        if self.config.monthly_limit > 0 and (self.cached_count + text_len) > self.config.monthly_limit:
            reason = (
                f"🛑 **已觸發每月安全上限保護，暫停 Google 翻譯！**\n\n"
                f"• Google 累計已翻譯：`{self.cached_count:,}` 字\n"
                f"• 本次欲翻譯：`{text_len:,}` 字\n"
                f"• 安全停止線：`{self.config.monthly_limit:,}` 字\n\n"
                f"💡 如需繼續翻譯，可在 `config.ini` 調高 `monthly_limit` 並重啟服務。"
            )
            return False, reason, None
        return True, None, None

    def get_usage(self) -> str:
        """查詢 Google 翻譯狀態"""
        target = self.to_google_target_lang(self.config.target_lang)
        return (
            f"🌐 **Google 翻譯運作狀態**\n"
            f"• 運作模式：`免金鑰 Web 翻譯 (完全免費、免綁卡)`\n"
            f"• 目標語言代碼：`{target}`\n"
            f"• 本次運行累計翻譯：`{self.cached_count:,}` 字\n"
            f"💡 *Google 翻譯無官方字數上限限制，適合大用量翻譯*"
        )


class TranslationManager:
    """統一翻譯管理模組，封裝 DeepL 與 Google 翻譯"""
    def __init__(self, config: Config):
        self.config = config
        self.deepl = DeepLTranslator(config)
        self.google = GoogleTranslator(config)

    def get_translator(self, engine: str):
        if engine.lower() == "google":
            return self.google
        return self.deepl

    def translate(self, text: str, engine: str = "deepl") -> Tuple[str, Optional[str], str]:
        """
        執行翻譯。
        回傳: (翻譯後文字, 偵測到的語言, 引擎顯示名稱)
        """
        engine_clean = engine.lower()
        if engine_clean == "google":
            trans_text, detected = self.google.translate(text)
            return trans_text, detected, "Google"
        else:
            trans_text, detected = self.deepl.translate(text)
            return trans_text, detected, "DeepL"

    def check_quota(self, text_len: int, engine: str = "deepl") -> Tuple[bool, Optional[str], Optional[str]]:
        """檢查特定引擎的額度與保護"""
        return self.get_translator(engine).check_quota(text_len)

    def get_usage(self, engine: str = "deepl") -> str:
        """取得特定引擎狀態"""
        return self.get_translator(engine).get_usage()

    def get_all_status(self, current_engine: str = "deepl") -> str:
        """取得包含當前引擎狀態的完整資訊"""
        curr_display = "Google 翻譯 🌐" if current_engine.lower() == "google" else "DeepL 翻譯 💎"
        deepl_status = self.deepl.get_usage()
        google_status = self.google.get_usage()
        return (
            f"⚙️ **目前使用引擎**：**{curr_display}**\n\n"
            f"{deepl_status}\n\n"
            f"----------------------------------------\n\n"
            f"{google_status}"
        )

    def validate_target_lang(self, raw_lang: str) -> Tuple[bool, str]:
        """
        驗證並標準化使用者輸入的 DeepL 目標語言標籤。
        回傳: (是否有效, 標準化後的語言代碼)
        """
        if not raw_lang or not raw_lang.strip():
            return False, ""
        normalized = Config.normalize_target_lang(raw_lang)
        supported = self.deepl.get_supported_target_langs()
        # 允許標準化的代碼或相容別名 (如 EN / PT)
        if normalized in supported or normalized in FALLBACK_DEEPL_TARGET_LANGS:
            return True, normalized
        return False, normalized

    @staticmethod
    def split_message(text: str, max_length: int = 4000) -> List[str]:
        return DeepLTranslator.split_message(text, max_length)
