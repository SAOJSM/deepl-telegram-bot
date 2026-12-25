"""
Telegram 翻譯機器人主程式 (bot.py)
整合 Telegram Bot API、DeepL 與 Google Translate API (雙模支援)，
支援使用者自選翻譯來源 (DeepL / Google)、自動語言偵測、長訊息智慧切分與個人偏好持久化儲存。
相容 Ubuntu 20.04+ (Python 3.8+)。
"""

import os
import sys
import time
import json
import logging
import signal
import threading
from typing import Dict, Optional
import telebot
from telebot import types
import deepl

from config_manager import load_config, Config
from translator import TranslationManager

# 設定日誌格式
logging.basicConfig(
    format="%(asctime)s [%(levelname)s] [%(name)s]: %(message)s",
    level=logging.INFO,
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("TranslatorBot")


class UserPreferenceManager:
    """使用者個人偏好設定管理器 (持久化儲存至 JSON 檔案)"""
    def __init__(self, filepath: str = "user_preferences.json", default_engine: str = "deepl"):
        self.filepath = filepath
        self.default_engine = default_engine
        self.preferences: Dict[str, str] = {}
        self.lock = threading.Lock()
        self._load()

    def _load(self):
        if os.path.exists(self.filepath):
            try:
                with open(self.filepath, "r", encoding="utf-8") as f:
                    self.preferences = json.load(f)
                logger.info(f"已成功載入 {len(self.preferences)} 位使用者的偏好設定。")
            except Exception as e:
                logger.warning(f"讀取 user_preferences.json 失敗: {e}，將使用預設值。")
                self.preferences = {}

    def _save(self):
        try:
            with open(self.filepath, "w", encoding="utf-8") as f:
                json.dump(self.preferences, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"儲存 user_preferences.json 失敗: {e}")

    def get_engine(self, user_id: int) -> str:
        with self.lock:
            return self.preferences.get(str(user_id), self.default_engine)

    def set_engine(self, user_id: int, engine: str):
        with self.lock:
            self.preferences[str(user_id)] = engine.lower()
            self._save()

    def toggle_engine(self, user_id: int) -> str:
        with self.lock:
            current = self.preferences.get(str(user_id), self.default_engine)
            new_engine = "google" if current == "deepl" else "deepl"
            self.preferences[str(user_id)] = new_engine
            self._save()
            return new_engine


def main():
    logger.info("啟動 Telegram 多引擎智慧翻譯機器人...")

    # 1. 載入設定檔
    try:
        config: Config = load_config("config.ini")
        logger.info(
            f"設定檔載入成功。目標語言: {config.target_lang}, "
            f"源語言: {config.source_lang or '自動偵測 (AUTO)'}, 預設引擎: {config.default_engine}"
        )
    except Exception as e:
        logger.critical(f"無法載入 config.ini: {e}")
        sys.exit(1)

    # 2. 初始化偏好管理器與翻譯管理器
    pref_manager = UserPreferenceManager(default_engine=config.default_engine)
    try:
        translator = TranslationManager(config)
    except Exception as e:
        logger.critical(f"無法初始化翻譯服務: {e}")
        sys.exit(1)

    # 3. 初始化 Telegram Bot
    try:
        # 使用多執行緒 (threaded=True) 提升訊息處理吞吐量
        bot = telebot.TeleBot(config.bot_token, parse_mode=None, threaded=True)
        bot_info = bot.get_me()
        logger.info(f"Telegram Bot 連線成功！機器人名稱: @{bot_info.username} (ID: {bot_info.id})")

        # 向 Telegram 官方註冊常用指令清單（聊天視窗左下角會出現 [/] 或 [Menu] 選單按鈕，點擊即可發送）
        try:
            bot_commands = [
                types.BotCommand("start", "🚀 啟動機器人並查看設定"),
                types.BotCommand("engine", "🔄 切換翻譯引擎 (DeepL / Google)"),
                types.BotCommand("lang", "🎯 設定翻譯目標語言 (例如: en-US)"),
                types.BotCommand("status", "📊 查詢翻譯引擎用量與狀態"),
                types.BotCommand("myid", "🆔 查詢個人 Telegram User ID"),
                types.BotCommand("help", "📖 使用說明與功能介紹")
            ]
            bot.set_my_commands(bot_commands)
            logger.info("已成功向 Telegram 註冊常用指令選單！")
        except Exception as e:
            logger.warning(f"註冊指令選單時發生警告 (非致命): {e}")

    except Exception as e:
        logger.critical(f"無法連線至 Telegram Bot API: {e}")
        sys.exit(1)

    # 快捷內聯按鈕鍵盤
    def get_quick_buttons(current_engine: str = "deepl"):
        engine_label = "DeepL 💎 (點此切換)" if current_engine == "deepl" else "Google 🌐 (點此切換)"
        markup = types.InlineKeyboardMarkup(row_width=2)
        btn_engine = types.InlineKeyboardButton(f"🔄 引擎：{engine_label}", callback_data="cmd_switch_engine")
        btn_lang = types.InlineKeyboardButton(f"🎯 目標語言：{config.target_lang} (/lang)", callback_data="cmd_lang")
        btn_status = types.InlineKeyboardButton("📊 查詢狀態 (/status)", callback_data="cmd_status")
        btn_myid = types.InlineKeyboardButton("🆔 我的 ID (/myid)", callback_data="cmd_myid")
        btn_help = types.InlineKeyboardButton("📖 使用說明 (/help)", callback_data="cmd_help")
        markup.add(btn_engine)
        markup.add(btn_lang)
        markup.add(btn_status, btn_myid)
        markup.add(btn_help)
        return markup

    # 引擎選擇專用鍵盤
    def get_engine_selector_buttons(current_engine: str):
        markup = types.InlineKeyboardMarkup(row_width=2)
        deepl_mark = "✅ " if current_engine == "deepl" else ""
        google_mark = "✅ " if current_engine == "google" else ""
        btn_deepl = types.InlineKeyboardButton(f"{deepl_mark}DeepL 💎 (精準自然)", callback_data="set_engine_deepl")
        btn_google = types.InlineKeyboardButton(f"{google_mark}Google 🌐 (多語言全面)", callback_data="set_engine_google")
        markup.add(btn_deepl, btn_google)
        return markup

    # ------------------ 指令處理 ------------------

    @bot.message_handler(commands=["start"])
    def handle_start(message: types.Message):
        user_id = message.from_user.id
        if not config.is_user_allowed(user_id):
            bot.reply_to(message, "⛔ 抱歉，您沒有使用此機器人的權限。")
            return

        current_engine = pref_manager.get_engine(user_id)
        engine_display = "DeepL 翻譯 💎 (語意自然精準)" if current_engine == "deepl" else "Google 翻譯 🌐 (支援度廣)"

        welcome_text = (
            f"👋 您好，{message.from_user.first_name}！\n\n"
            "我是 **多引擎智慧翻譯機器人** 🤖🌐\n"
            "只要直接傳送任何文字或轉傳訊息給我，我將自動為您即時翻譯！\n\n"
            f"📌 **目前翻譯設定：**\n"
            f"• 來源語言：`{config.source_lang or '自動偵測 (AUTO)'}`\n"
            f"• 目標語言：`{config.target_lang}`\n"
            f"• 當前引擎：**{engine_display}**\n\n"
            "💡 **您可以直接點擊下方按鈕切換引擎，或透過左下角 [/] 選單發送指令：**"
        )
        bot.reply_to(message, welcome_text, parse_mode="Markdown", reply_markup=get_quick_buttons(current_engine))

    @bot.message_handler(commands=["engine"])
    def handle_engine(message: types.Message):
        user_id = message.from_user.id
        if not config.is_user_allowed(user_id):
            return

        current_engine = pref_manager.get_engine(user_id)
        engine_name = "DeepL 翻譯 💎" if current_engine == "deepl" else "Google 翻譯 🌐"

        text = (
            f"🔄 **翻譯引擎設定**\n\n"
            f"• 目前為您選用的引擎：**{engine_name}**\n\n"
            "💎 **DeepL 翻譯**：基於神經網路的高品質自然流暢翻譯，適合中英日德法等語系。\n"
            "🌐 **Google 翻譯**：涵蓋上百種語言，無嚴格字數限制，支援官方 API 與免費雙模式。\n\n"
            "👇 請直接點擊下方按鈕切換您的專屬翻譯引擎："
        )
        bot.reply_to(message, text, parse_mode="Markdown", reply_markup=get_engine_selector_buttons(current_engine))

    @bot.message_handler(commands=["help"])
    def handle_help(message: types.Message):
        user_id = message.from_user.id
        if not config.is_user_allowed(user_id):
            return

        current_engine = pref_manager.get_engine(user_id)
        help_text = (
            "📖 **使用說明**\n\n"
            "1. **直接翻譯**：傳送單字、句子、長文章，甚至程式註解或外語對話。\n"
            "2. **轉傳翻譯**：直接將其他群組或頻道的訊息轉傳至此，機器人會擷取文字自動翻譯。\n"
            "3. **切換引擎**：輸入 `/engine` 或點擊按鈕，可隨時在 **DeepL** 與 **Google** 之間切換。\n"
            "4. **自動切分**：若文章長度超過 Telegram 的 4096 字元限制，機器人會智慧分段依序回傳。\n"
            "5. **語言設定**：輸入 `/lang` 或 `/lang 語言代碼`（例如 `/lang en-US`）即可設定目標語言，並自動同步至 `config.ini`。\n\n"
            "點擊下方按鈕或輸入 /status 可隨時查看當前翻譯用量與狀態！"
        )
        bot.reply_to(message, help_text, parse_mode="Markdown", reply_markup=get_quick_buttons(current_engine))

    # ------------------ 目標語言設定輔助函式 ------------------

    def apply_target_lang(chat_id: int, raw_lang: str, user_id: int, reply_to_message: Optional[types.Message] = None):
        is_valid, normalized = translator.validate_target_lang(raw_lang)
        current_engine = pref_manager.get_engine(user_id)
        if not is_valid:
            err_msg = (
                f"❌ 無效的 DeepL 語言標籤：`{raw_lang}`\n\n"
                "請輸入正確的 DeepL 目標語言代碼，例如：\n"
                "• `ZH-HANT`（繁體中文）、`ZH-HANS`（簡體中文）\n"
                "• `EN-US`（美式英文）、`EN-GB`（英式英文）\n"
                "• `JA`（日文）、`KO`（韓文）、`DE`（德文）、`FR`（法文）、`ES`（西班牙文）\n\n"
                "💡 您可以重新輸入 `/lang en-US` 進行設定。"
            )
            if reply_to_message:
                bot.reply_to(reply_to_message, err_msg, parse_mode="Markdown")
            else:
                bot.send_message(chat_id, err_msg, parse_mode="Markdown")
            return

        new_lang = config.set_target_lang(normalized)
        logger.info(f"使用者 [{user_id}] 已將目標語言變更為: {new_lang} (已同步寫入 {config.config_path})")
        ok_msg = (
            f"✅ 已將翻譯目標語言設定為：`{new_lang}`\n"
            f"📄 `{config.config_path}` 已同步更新完成！"
        )
        if reply_to_message:
            bot.reply_to(reply_to_message, ok_msg, parse_mode="Markdown", reply_markup=get_quick_buttons(current_engine))
        else:
            bot.send_message(chat_id, ok_msg, parse_mode="Markdown", reply_markup=get_quick_buttons(current_engine))

    def process_lang_step(message: types.Message):
        user_id = message.from_user.id
        if not config.is_user_allowed(user_id):
            return

        if not message.text:
            bot.reply_to(message, "⚠️ 請輸入文字格式的 DeepL 語言標籤（例如：`en-US`）。", parse_mode="Markdown")
            return

        raw_input = message.text.strip()
        if raw_input.lower() in ("/cancel", "cancel", "取消"):
            bot.reply_to(message, "❎ 已取消變更目標語言。")
            return

        if raw_input.startswith("/"):
            if raw_input.lower().startswith("/lang ") or raw_input.lower().startswith("/target "):
                arg = raw_input.split(maxsplit=1)[1]
                apply_target_lang(message.chat.id, arg, user_id, message)
            else:
                bot.reply_to(message, "ℹ️ 已取消語言設定流程，請重新發送您的指令。")
            return

        apply_target_lang(message.chat.id, raw_input, user_id, message)

    def send_lang_prompt(chat_id: int, reply_to_message: Optional[types.Message] = None):
        prompt_text = (
            f"🎯 **設定翻譯目標語言**\n\n"
            f"• 目前目標語言：`{config.target_lang}`\n\n"
            "請直接回覆欲設定的 **DeepL 語言標籤**（例如：`en-US`），或輸入 `/cancel` 取消。\n\n"
            "📚 **常見 DeepL 目標語言代碼參考：**\n"
            "• `ZH-HANT`：繁體中文\n"
            "• `ZH-HANS`：簡體中文\n"
            "• `EN-US`：美式英文 / `EN-GB`：英式英文\n"
            "• `JA`：日文 / `KO`：韓文\n"
            "• `DE`：德文 / `FR`：法文 / `ES`：西班牙文\n"
            "• `IT`：義大利文 / `PT-BR`：巴西葡文 / `RU`：俄文\n"
            "• `VI`：越南文 / `TH`：泰文 / `ID`：印尼文\n\n"
            "💡 也可直接使用指令格式：`/lang en-US`"
        )
        if reply_to_message:
            sent_msg = bot.reply_to(reply_to_message, prompt_text, parse_mode="Markdown")
        else:
            sent_msg = bot.send_message(chat_id, prompt_text, parse_mode="Markdown")
        bot.register_next_step_handler(sent_msg, process_lang_step)

    @bot.message_handler(commands=["lang", "target"])
    def handle_lang(message: types.Message):
        user_id = message.from_user.id
        if not config.is_user_allowed(user_id):
            return

        parts = message.text.strip().split(maxsplit=1)
        if len(parts) > 1 and parts[1].strip():
            apply_target_lang(message.chat.id, parts[1], user_id, message)
        else:
            send_lang_prompt(message.chat.id, message)

    @bot.message_handler(commands=["status"])
    def handle_status(message: types.Message):
        user_id = message.from_user.id
        if not config.is_user_allowed(user_id):
            return

        bot.send_chat_action(message.chat.id, "typing")
        current_engine = pref_manager.get_engine(user_id)
        status_info = translator.get_all_status(current_engine=current_engine)
        status_text = (
            f"⚙️ **機器人運作狀態**：正常運行中 ✅\n"
            f"🌐 **源語言設定**：`{config.source_lang or '自動偵測 (AUTO)'}`\n"
            f"🎯 **目標語言設定**：`{config.target_lang}`\n\n"
            f"{status_info}"
        )
        bot.reply_to(message, status_text, parse_mode="Markdown", reply_markup=get_quick_buttons(current_engine))

    @bot.message_handler(commands=["myid"])
    def handle_myid(message: types.Message):
        user_id = message.from_user.id
        current_engine = pref_manager.get_engine(user_id)
        reply = (
            f"您的 Telegram User ID 為：`{user_id}`\n\n"
            f"若需將此機器人設定為私人專用，可在 `config.ini` 的 `allowed_user_ids` 加入此 ID。"
        )
        bot.reply_to(message, reply, parse_mode="Markdown", reply_markup=get_quick_buttons(current_engine))

    # ------------------ 內聯按鈕回調處理 ------------------

    @bot.callback_query_handler(func=lambda call: True)
    def handle_callback(call: types.CallbackQuery):
        user_id = call.from_user.id
        if not config.is_user_allowed(user_id):
            bot.answer_callback_query(call.id, "⛔ 您沒有使用權限。", show_alert=True)
            return

        # 一鍵快速切換引擎按鈕
        if call.data == "cmd_switch_engine":
            new_engine = pref_manager.toggle_engine(user_id)
            new_display = "DeepL 翻譯 💎" if new_engine == "deepl" else "Google 翻譯 🌐"
            bot.answer_callback_query(call.id, f"✅ 已為您切換為：{new_display}")
            try:
                bot.edit_message_reply_markup(
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    reply_markup=get_quick_buttons(new_engine)
                )
            except Exception:
                pass

        # 指定切換為 DeepL
        elif call.data == "set_engine_deepl":
            pref_manager.set_engine(user_id, "deepl")
            bot.answer_callback_query(call.id, "✅ 已切換為 DeepL 翻譯 💎")
            try:
                bot.edit_message_reply_markup(
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    reply_markup=get_engine_selector_buttons("deepl")
                )
            except Exception:
                pass

        # 指定切換為 Google
        elif call.data == "set_engine_google":
            pref_manager.set_engine(user_id, "google")
            bot.answer_callback_query(call.id, "✅ 已切換為 Google 翻譯 🌐")
            try:
                bot.edit_message_reply_markup(
                    chat_id=call.message.chat.id,
                    message_id=call.message.message_id,
                    reply_markup=get_engine_selector_buttons("google")
                )
            except Exception:
                pass

        elif call.data == "cmd_lang":
            bot.answer_callback_query(call.id)
            send_lang_prompt(call.message.chat.id)

        elif call.data == "cmd_status":
            bot.answer_callback_query(call.id, "正在查詢狀態...")
            current_engine = pref_manager.get_engine(user_id)
            status_info = translator.get_all_status(current_engine=current_engine)
            status_text = (
                f"⚙️ **機器人運作狀態**：正常運行中 ✅\n"
                f"🌐 **源語言設定**：`{config.source_lang or '自動偵測 (AUTO)'}`\n"
                f"🎯 **目標語言設定**：`{config.target_lang}`\n\n"
                f"{status_info}"
            )
            bot.send_message(
                call.message.chat.id,
                status_text,
                parse_mode="Markdown",
                reply_markup=get_quick_buttons(current_engine)
            )

        elif call.data == "cmd_myid":
            bot.answer_callback_query(call.id)
            current_engine = pref_manager.get_engine(user_id)
            reply = (
                f"您的 Telegram User ID 為：`{user_id}`\n\n"
                f"若需將此機器人設定為私人專用，可在 `config.ini` 的 `allowed_user_ids` 加入此 ID。"
            )
            bot.send_message(
                call.message.chat.id,
                reply,
                parse_mode="Markdown",
                reply_markup=get_quick_buttons(current_engine)
            )

        elif call.data == "cmd_help":
            bot.answer_callback_query(call.id)
            current_engine = pref_manager.get_engine(user_id)
            help_text = (
                "📖 **使用說明**\n\n"
                "1. **直接翻譯**：傳送單字、句子、長文章，甚至程式註解或外語對話。\n"
                "2. **轉傳翻譯**：直接將其他群組或頻道的訊息轉傳至此，機器人會擷取文字自動翻譯。\n"
                "3. **切換引擎**：輸入 `/engine` 或點擊按鈕，可隨時在 **DeepL** 與 **Google** 之間切換。\n"
                "4. **自動切分**：長文章會智慧分段依序回傳。\n"
                "5. **語言設定**：輸入 `/lang` 或 `/lang 語言代碼`（例如 `/lang en-US`）即可設定目標語言，並自動同步至 `config.ini`。"
            )
            bot.send_message(
                call.message.chat.id,
                help_text,
                parse_mode="Markdown",
                reply_markup=get_quick_buttons(current_engine)
            )

    # ------------------ 訊息翻譯處理 ------------------

    @bot.message_handler(content_types=["text"])
    def handle_translation(message: types.Message):
        user_id = message.from_user.id

        # 權限檢查
        if not config.is_user_allowed(user_id):
            logger.warning(f"拒絕未授權使用者請求: {user_id} (@{message.from_user.username})")
            bot.reply_to(message, "⛔ 您沒有使用此機器人的權限。")
            return

        text = message.text.strip()
        if not text:
            return

        # 忽視以 / 開頭的無效指令
        if text.startswith("/"):
            return

        # 取得使用者目前選擇的翻譯引擎
        engine = pref_manager.get_engine(user_id)

        # 檢查該引擎每月額度安全保護線
        can_proceed, stop_reason, warning_note = translator.check_quota(len(text), engine=engine)
        if not can_proceed:
            logger.warning(f"使用者 [{user_id}] 在 [{engine}] 觸發每月安全額度上限，已停止翻譯。")
            bot.reply_to(message, stop_reason, parse_mode="Markdown", reply_markup=get_quick_buttons(engine))
            return

        # 顯示正在輸入狀態 (Typing...)
        try:
            bot.send_chat_action(message.chat.id, "typing")
        except Exception:
            pass

        start_time = time.time()
        logger.info(f"收到來自 [{user_id}] 的翻譯請求 (長度: {len(text)} 字元, 引擎: {engine})")

        try:
            # 執行翻譯
            translated_text, detected_lang, engine_display = translator.translate(text, engine=engine)
            elapsed = time.time() - start_time

            if not translated_text:
                bot.reply_to(message, "⚠️ 翻譯結果為空。")
                return

            # 是否顯示預警或語言提示
            prefix = f"{warning_note}\n\n" if warning_note else ""
            header = (
                f"🌐 [{engine_display} | {detected_lang} ➔ {config.target_lang}]\n\n"
                if (config.show_detected_lang and detected_lang)
                else ""
            )

            full_reply = f"{prefix}{header}{translated_text}"

            # 切分超出長度限制的訊息
            chunks = translator.split_message(full_reply, max_length=4000)
            for idx, chunk in enumerate(chunks):
                if idx == 0:
                    bot.reply_to(message, chunk)
                else:
                    bot.send_message(message.chat.id, chunk)

            logger.info(f"翻譯完成 (耗時: {elapsed:.2f}s, 引擎: {engine_display}, 偵測語言: {detected_lang})")

        except deepl.QuotaExceededException:
            logger.error("DeepL 翻譯額度已用盡！")
            bot.reply_to(
                message,
                "⚠️ DeepL API 額度已用盡！建議您發送 `/engine` 切換至 **Google 翻譯** 繼續使用。",
                parse_mode="Markdown"
            )
        except deepl.AuthorizationException:
            logger.error("DeepL API Key 認證失敗！")
            bot.reply_to(
                message,
                "❌ DeepL API Key 無效，請檢查伺服器 config.ini 設定，或發送 `/engine` 切換至 **Google 翻譯**。"
            )
        except deepl.TooManyRequestsException:
            logger.warning("DeepL API 頻率過高 (Rate Limit)！")
            bot.reply_to(message, "⏳ 請求過於頻繁，請稍候片刻再試，或切換至 Google 翻譯。")
        except Exception as e:
            logger.error(f"翻譯過程發生錯誤: {e}", exc_info=True)
            bot.reply_to(message, f"❌ 翻譯時發生錯誤：{str(e)}")

    # 4. 優雅終止訊號處理
    def shutdown_handler(signum, frame):
        logger.info("接收到終止訊號，準備安全停止 Telegram Bot...")
        bot.stop_polling()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown_handler)
    signal.signal(signal.SIGTERM, shutdown_handler)

    # 5. 啟動無窮輪詢 (自動重連機制)
    logger.info("機器人啟動成功，開始監聽 Telegram 訊息...")
    bot.infinity_polling(timeout=20, long_polling_timeout=20)


if __name__ == "__main__":
    main()
