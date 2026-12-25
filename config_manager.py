"""
設定檔管理模組 (config_manager.py)
讀取並驗證 config.ini 中的所有設定項目
"""

import os
import re
import sys
import threading
import configparser
from typing import List, Optional

class Config:
    def __init__(self, config_path: str = "config.ini"):
        self.config_path = config_path
        self.parser = configparser.ConfigParser()
        self._lock = threading.Lock()
        
        if not os.path.exists(config_path):
            raise FileNotFoundError(
                f"找不到設定檔: {config_path}！請參考 config.ini.example 建立並填寫設定。"
            )
            
        # 使用 utf-8 讀取設定檔
        self.parser.read(config_path, encoding="utf-8")
        
        # 讀取 Telegram 設定
        self.bot_token: str = self.get_str("telegram", "bot_token", required=True)
        raw_allowed_ids = self.get_str("telegram", "allowed_user_ids", default="")
        self.allowed_user_ids: List[int] = []
        if raw_allowed_ids.strip():
            for uid in raw_allowed_ids.split(","):
                clean_uid = uid.strip()
                if clean_uid.isdigit():
                    self.allowed_user_ids.append(int(clean_uid))

        # 讀取 DeepL 設定
        self.deepl_api_key: str = self.get_str("deepl", "api_key", required=True)
        self.deepl_server_url: Optional[str] = self.get_str("deepl", "server_url", default=None)
        if self.deepl_server_url and not self.deepl_server_url.strip():
            self.deepl_server_url = None

        # 每月額度保護設定 (預設上限 490,000 字元，留 1 萬字安全緩衝；90% 提示預警)
        self.monthly_limit: int = self.get_int("deepl", "monthly_limit", default=490000)
        self.warning_percent: int = self.get_int("deepl", "warning_percent", default=90)

        # 讀取 翻譯設定
        # 預設翻譯引擎 (選填: deepl 或 google，預設為 deepl)
        raw_engine = self.get_str("translation", "default_engine", default="deepl").strip().lower()
        self.default_engine: str = raw_engine if raw_engine in ("deepl", "google") else "deepl"

        raw_source = self.get_str("translation", "source_lang", default="AUTO").strip().upper()
        # AUTO 或空字串均視為 None (DeepL 自動偵測)
        self.source_lang: Optional[str] = None if raw_source in ("", "AUTO", "NONE") else raw_source

        # 目標語言，預設為繁體中文 ZH-HANT
        raw_target = self.get_str("translation", "target_lang", default="ZH-HANT")
        self.target_lang: str = self.normalize_target_lang(raw_target)

        # 顯示設定
        self.show_detected_lang: bool = self.get_bool("translation", "show_detected_lang", default=True)

    def get_str(self, section: str, key: str, default: Optional[str] = None, required: bool = False) -> str:
        try:
            val = self.parser.get(section, key).strip()
            if required and not val:
                raise ValueError(f"設定檔中 [{section}] -> {key} 不可為空！")
            return val
        except (configparser.NoSectionError, configparser.NoOptionError):
            if required:
                raise ValueError(f"設定檔缺少必要區塊或選項: [{section}] -> {key}")
            return default if default is not None else ""

    def get_int(self, section: str, key: str, default: int = 0) -> int:
        try:
            val = self.parser.get(section, key).strip()
            if not val:
                return default
            return int(val)
        except (configparser.NoSectionError, configparser.NoOptionError, ValueError):
            return default

    def get_bool(self, section: str, key: str, default: bool = False) -> bool:
        try:
            return self.parser.getboolean(section, key)
        except (configparser.NoSectionError, configparser.NoOptionError, ValueError):
            return default

    @staticmethod
    def normalize_target_lang(lang: str) -> str:
        """標準化目標語言代碼"""
        normalized = (lang or "ZH-HANT").strip().upper()
        # DeepL 官方標準: 繁體中文為 ZH-HANT, 簡體中文為 ZH 或 ZH-HANS
        if normalized in ("ZH-TW", "ZH-HK", "TRADITIONAL CHINESE"):
            return "ZH-HANT"
        elif normalized in ("ZH-CN", "SIMPLIFIED CHINESE"):
            return "ZH-HANS"
        return normalized

    def set_target_lang(self, new_lang: str) -> str:
        """更新記憶體中的目標語言並同步寫回 config.ini（保留原有註解與格式）"""
        normalized = self.normalize_target_lang(new_lang)
        with self._lock:
            self.target_lang = normalized
            if not self.parser.has_section("translation"):
                self.parser.add_section("translation")
            self.parser.set("translation", "target_lang", normalized)
            self._update_ini_value("translation", "target_lang", normalized)
        return normalized

    def _update_ini_value(self, section: str, key: str, value: str) -> None:
        """更新 config.ini 中指定 section/key 的值，同時保留註解與排版"""
        with open(self.config_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

        section_pattern = re.compile(r"^\s*\[([^\]]+)\]\s*(?:[#;].*)?$")
        key_pattern = re.compile(
            rf"^(\s*{re.escape(key)}\s*[=:]\s*)([^#;\r\n]*?)(\s*(?:[#;].*)?)(\r?\n)?$",
            re.IGNORECASE,
        )

        in_target_section = False
        section_found = False
        key_updated = False
        section_end_idx = len(lines)

        for idx, line in enumerate(lines):
            sec_match = section_pattern.match(line)
            if sec_match:
                if in_target_section:
                    section_end_idx = idx
                    break
                if sec_match.group(1).strip().lower() == section.lower():
                    in_target_section = True
                    section_found = True
                continue

            if in_target_section:
                key_match = key_pattern.match(line)
                if key_match:
                    prefix, _, comment, newline = key_match.groups()
                    nl = newline if newline is not None else ("\n" if line.endswith("\n") else "")
                    comment_part = comment or ""
                    lines[idx] = f"{prefix}{value}{comment_part}{nl}"
                    key_updated = True
                    break

        if not key_updated:
            new_line = f"{key} = {value}\n"
            if section_found:
                if section_end_idx > 0 and not lines[section_end_idx - 1].endswith("\n"):
                    lines[section_end_idx - 1] += "\n"
                lines.insert(section_end_idx, new_line)
            else:
                if lines and not lines[-1].endswith("\n"):
                    lines[-1] += "\n"
                lines.append(f"\n[{section}]\n{new_line}")

        with open(self.config_path, "w", encoding="utf-8") as f:
            f.writelines(lines)

    def is_user_allowed(self, user_id: int) -> bool:
        """檢查該使用者是否有權限使用機器人 (若名單為空則允許所有人)"""
        if not self.allowed_user_ids:
            return True
        return user_id in self.allowed_user_ids


def load_config(config_path: str = "config.ini") -> Config:
    return Config(config_path)
