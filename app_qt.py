# Импорт стандартных модулей
import time      # таймеры: замеры времени для JOIN_TIMEOUT, интервалов опроса
import os        # работа с путями, смена рабочей директории
import sys       # sys.exit для аварийного выхода
import ctypes    # загрузка steam_api64.dll и настройка сигнатур функций
import re        # регулярки для парсинга ID лобби из буфера обмена

# PyQt5: виджеты и базовые классы
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QScrollArea, QTextEdit
)
# QTimer — вместо while-цикла из pygame; Qt — перечисление (курсор, флаги)
from PyQt5.QtCore import QTimer, Qt

# Делаем рабочей директорией папку скрипта — иначе Steam не найдёт steam_appid.txt,
# а Windows — steam_api64.dll (поиск DLL идёт по текущей директории и PATH).
script_dir = os.path.dirname(os.path.abspath(__file__))
os.chdir(script_dir)
if hasattr(os, "add_dll_directory"):
    os.add_dll_directory(script_dir)
# Дополнительно подсовываем путь через kernel32 — на случай старого Python/Windows
try:
    ctypes.windll.kernel32.SetDllDirectoryW(script_dir)
except AttributeError:
    pass

# Папка для заметок по игрокам: players/<steamid64>.txt. Создаём, если нет.
NOTES_DIR = os.path.join(script_dir, "players")
os.makedirs(NOTES_DIR, exist_ok=True)

# Проверяем наличие DLL и грузим её. Без DLL работать нечем — сразу выходим.
dll_path = os.path.join(script_dir, "steam_api64.dll")
if not os.path.exists(dll_path):
    print(f"ОШИБКА: Файл {dll_path} не найден в папке со скриптом!")
    sys.exit(1)

try:
    steam_api = ctypes.CDLL(dll_path)
except OSError as e:
    print(f"ОШИБКА: Не удалось загрузить steam_api64.dll: {e}")
    sys.exit(1)

# --- Базовые функции SteamAPI ---
# ВАЖНО: эта DLL собрана со старой версией SDK, в ней НЕТ SteamAPI_InitFlat
# и версионированных аксессоров (SteamAPI_SteamMatchmaking_v009 и т.п.),
# поэтому используем SteamAPI_Init + SteamClient() + GetISteamXxx().
steam_api.SteamAPI_Init.argtypes = []
steam_api.SteamAPI_Init.restype = ctypes.c_bool   # C++ bool → c_bool
steam_api.SteamAPI_RunCallbacks.argtypes = []
steam_api.SteamAPI_RunCallbacks.restype = None
steam_api.SteamAPI_Shutdown.argtypes = []
steam_api.SteamAPI_Shutdown.restype = None

steam_api.SteamClient.argtypes = []
steam_api.SteamClient.restype = ctypes.c_void_p   # указатель на ISteamClient

steam_api.SteamAPI_GetHSteamUser.argtypes = []
steam_api.SteamAPI_GetHSteamUser.restype = ctypes.c_uint32
steam_api.SteamAPI_GetHSteamPipe.argtypes = []
steam_api.SteamAPI_GetHSteamPipe.restype = ctypes.c_uint32

# Получение интерфейсов через ISteamClient. Первый аргумент — self (ISteamClient*),
# потом user, pipe и имя версии интерфейса строкой (регистр важен!).
steam_api.SteamAPI_ISteamClient_GetISteamMatchmaking.argtypes = [
    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p
]
steam_api.SteamAPI_ISteamClient_GetISteamMatchmaking.restype = ctypes.c_void_p

steam_api.SteamAPI_ISteamClient_GetISteamFriends.argtypes = [
    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p
]
steam_api.SteamAPI_ISteamClient_GetISteamFriends.restype = ctypes.c_void_p

# --- Методы Matchmaking ---
# Используем только те, что реально работают в этой DLL:
# GetLobbyMemberByIndex и GetFriendPersonaName здесь падают с access violation,
# поэтому список участников берём из лобби-данных (ключ "Members").
steam_api.SteamAPI_ISteamMatchmaking_JoinLobby.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
steam_api.SteamAPI_ISteamMatchmaking_JoinLobby.restype = ctypes.c_uint64  # SteamAPICall_t
steam_api.SteamAPI_ISteamMatchmaking_LeaveLobby.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
steam_api.SteamAPI_ISteamMatchmaking_LeaveLobby.restype = None
steam_api.SteamAPI_ISteamMatchmaking_RequestLobbyData.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
steam_api.SteamAPI_ISteamMatchmaking_RequestLobbyData.restype = ctypes.c_bool

steam_api.SteamAPI_ISteamMatchmaking_GetNumLobbyMembers.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
steam_api.SteamAPI_ISteamMatchmaking_GetNumLobbyMembers.restype = ctypes.c_int

steam_api.SteamAPI_ISteamMatchmaking_GetLobbyOwner.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
steam_api.SteamAPI_ISteamMatchmaking_GetLobbyOwner.restype = ctypes.c_uint64

# GetLobbyData: возвращает const char* (указатель на внутренний буфер Steam).
# Копировать строку не нужно — ctypes сам декодирует при чтении .value.
steam_api.SteamAPI_ISteamMatchmaking_GetLobbyData.argtypes = [
    ctypes.c_void_p, ctypes.c_uint64, ctypes.c_char_p
]
steam_api.SteamAPI_ISteamMatchmaking_GetLobbyData.restype = ctypes.c_char_p


class SteamWrapper:
    """Тонкая обёртка над SteamAPI: получает указатели на интерфейсы один раз
    и предоставляет удобные методы для работы с лобби."""

    def __init__(self):
        client = steam_api.SteamClient()
        if not client:
            raise RuntimeError("SteamClient() вернул NULL — Steam API не инициализирован")

        # pipe и user нужны для GetISteamXxx(). После SteamAPI_Init они уже
        # созданы — просто берём их значения.
        pipe = steam_api.SteamAPI_GetHSteamPipe()
        user = steam_api.SteamAPI_GetHSteamUser()

        # Matchmaking: рабочая версия в этой DLL — только v009.
        # ВАЖНО: регистр "SteamMatchMaking009" (заглавная M в середине слова),
        # иначе GetISteamMatchmaking вернёт NULL — сравнение там регистрозависимое.
        self.matchmaking = None
        for v in ("SteamMatchMaking009",):
            ptr = steam_api.SteamAPI_ISteamClient_GetISteamMatchmaking(
                client, user, pipe, v.encode("ascii")
            )
            if ptr:
                self.matchmaking = ptr
                break

        if not self.matchmaking:
            raise RuntimeError("Не удалось получить ISteamMatchmaking")

        # Friends: получаем интерфейс на будущее. Методы GetFriendPersonaName
        # в этой DLL падают, но сам указатель валиден.
        self.friends = None
        for v in ("SteamFriends018",):
            ptr = steam_api.SteamAPI_ISteamClient_GetISteamFriends(
                client, user, pipe, v.encode("ascii")
            )
            if ptr:
                self.friends = ptr
                break

    def JoinLobby(self, lobby_id):
        steam_api.SteamAPI_ISteamMatchmaking_JoinLobby(self.matchmaking, lobby_id)

    def LeaveLobby(self, lobby_id):
        steam_api.SteamAPI_ISteamMatchmaking_LeaveLobby(self.matchmaking, lobby_id)

    def RequestLobbyData(self, lobby_id):
        steam_api.SteamAPI_ISteamMatchmaking_RequestLobbyData(self.matchmaking, lobby_id)

    def GetNumLobbyMembers(self, lobby_id):
        return steam_api.SteamAPI_ISteamMatchmaking_GetNumLobbyMembers(self.matchmaking, lobby_id)

    def GetLobbyOwner(self, lobby_id):
        return steam_api.SteamAPI_ISteamMatchmaking_GetLobbyOwner(self.matchmaking, lobby_id)

    def GetLobbyData(self, lobby_id, key: bytes):
        # key передаём как bytes (b"Members"), а не str — иначе ctypes не примет
        return steam_api.SteamAPI_ISteamMatchmaking_GetLobbyData(
            self.matchmaking, lobby_id, key
        )


# --- Тайминги ---
POLL_INTERVAL = 2.0             # как часто опрашивать список участников
CLIPBOARD_CHECK_INTERVAL = 1.0  # как часто смотреть буфер обмена
JOIN_TIMEOUT = 10.0             # сколько ждать после JoinLobby до первого опроса
                                # (лобби-данные приходят не мгновенно)


def extract_lobby_id(text):
    """Достаёт ID лобби из строки. Поддерживает два формата:
    1) steam://joinlobby/8930/<id>  — ссылка-приглашение из Steam
    2) просто длинное число (15–20 цифр) — например, скопированный из консоли."""
    if not text:
        return None
    m = re.search(r"steam://joinlobby/8930/(\d+)", text)
    if m:
        return m.group(1)
    m = re.search(r"^\s*(\d{15,20})\s*$", text)
    return m.group(1) if m else None


def load_note(steamid64):
    """Читает заметку игрока из players/<steamid64>.txt. Нет файла — пустая строка."""
    fp = os.path.join(NOTES_DIR, f"{steamid64}.txt")
    if os.path.exists(fp):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                return f.read()
        except Exception:
            pass
    return ""


def save_note(steamid64, text):
    """Пишет заметку. При ошибке — просто логируем, не роняем приложение."""
    fp = os.path.join(NOTES_DIR, f"{steamid64}.txt")
    try:
        with open(fp, "w", encoding="utf-8") as f:
            f.write(text)
    except Exception as e:
        print(f"[!] Ошибка сохранения: {e}")


def parse_members_string(text):
    """Civ V хранит список игроков в лобби-данных строкой вида
    'Name@SteamID, Name@SteamID, ...'. Возвращает [(name, steamid), ...]."""
    result = []
    for entry in text.split(","):
        entry = entry.strip()
        if not entry or "@" not in entry:
            continue
        # rsplit по '@': имя теоретически может содержать '@', а SteamID — нет
        name, sid = entry.rsplit("@", 1)
        name = name.strip()
        sid = sid.strip()
        if not (sid.isdigit() and 17 <= len(sid) <= 20):
            continue
        result.append((name, sid))
    return result


def get_lobby_members(steamworks, lobby_id, current_members):
    """Возвращает список участников лобби в виде словарей:
    {steamid64, name, note}. Старается сохранить существующие словари,
    чтобы не терять введённые пользователем заметки при перерисовке."""
    members = []
    try:
        # В этой DLL GetLobbyMemberByIndex сломан (возвращает 0),
        # поэтому читаем ключ "Members"/"members" из лобби-данных.
        data_bytes = None
        for key in (b"Members", b"members"):
            try:
                d = steamworks.GetLobbyData(lobby_id, key)
                if d:
                    data_bytes = d
                    break
            except Exception:
                continue

        # Fallback: ключа ещё нет (например, сразу после входа) — показываем
        # хотя бы хоста через GetLobbyOwner.
        if not data_bytes:
            try:
                owner = steamworks.GetLobbyOwner(lobby_id)
                if owner:
                    sid = str(owner)
                    existing = next((m for m in current_members if m["steamid64"] == sid), None)
                    if existing:
                        members.append(existing)
                    else:
                        members.append({
                            "steamid64": sid,
                            "name": "<host>",
                            "note": load_note(sid),
                        })
            except Exception:
                pass
            return members

        text = data_bytes.decode("utf-8", "replace")
        for name, sid in parse_members_string(text):
            existing = next((m for m in current_members if m["steamid64"] == sid), None)
            if existing:
                # Если в лобби-данных имя свежее (игрок сменил ник) — обновляем
                if name and name != existing.get("name"):
                    existing["name"] = name
                members.append(existing)
            else:
                members.append({
                    "steamid64": sid,
                    "name": name or "<unknown>",
                    "note": load_note(sid),
                })
    except Exception as e:
        print(f"[!] Ошибка получения участников: {e}")
    return members


class MemberWidget(QWidget):
    """Одна строка игрока: ссылка на профиль, поле для заметки, кнопка сохранения."""

    def __init__(self, member_data, on_save, on_link_click):
        super().__init__()
        # member_data — тот же словарь, что в current_members: правим его напрямую
        self.member_data = member_data
        self.on_save = on_save
        self.on_link_click = on_link_click

        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)

        left = QVBoxLayout()

        # Ссылка на профиль: клик копирует URL в буфер обмена
        url = f"https://steamcommunity.com/profiles/{member_data['steamid64']}"
        self.link_label = QLabel(f"{url} - {member_data['name']}")
        self.link_label.setStyleSheet("color: rgb(200, 220, 255);")
        self.link_label.setCursor(Qt.PointingHandCursor)
        self.link_label.mousePressEvent = lambda e: self.on_link_click(member_data["steamid64"])
        left.addWidget(self.link_label)

        # Поле заметки. Ограничиваем высоту, чтобы список не разъезжался.
        self.note_edit = QTextEdit()
        self.note_edit.setPlainText(member_data["note"])
        self.note_edit.setMaximumHeight(90)
        self.note_edit.textChanged.connect(self._note_changed)
        left.addWidget(self.note_edit)

        layout.addLayout(left, 1)

        self.save_btn = QPushButton("СОХРАНИТЬ")
        self.save_btn.setFixedWidth(120)
        self.save_btn.clicked.connect(self._save_clicked)
        layout.addWidget(self.save_btn)

    def _note_changed(self):
        # Синхронизируем словарь с полем ввода, чтобы данные не потерялись
        # при перерисовке (poll-таймер пересобирает виджеты)
        self.member_data["note"] = self.note_edit.toPlainText()

    def _save_clicked(self):
        self.on_save(self.member_data["steamid64"], self.member_data["note"])
        # Визуальный отклик: кнопка на секунду зеленеет
        self.save_btn.setStyleSheet("background-color: rgb(50, 200, 50);")
        QTimer.singleShot(1000, lambda: self.save_btn.setStyleSheet(""))


class MainWindow(QMainWindow):
    """Главное окно: заголовок, список игроков, строка статуса."""

    def __init__(self, steamworks):
        super().__init__()
        self.steamworks = steamworks
        self.setWindowTitle("Civ V Lobby Tracker")
        self.resize(1000, 800)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        self.title_label = QLabel("Скопируйте ссылку на лобби из Steam в буфер обмена...")
        self.title_label.setStyleSheet("color: white; font-size: 14pt;")
        root.addWidget(self.title_label)

        # Короткие уведомления вроде "Ссылка скопирована!"
        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: rgb(50, 255, 50);")
        root.addWidget(self.status_label)

        # Область прокрутки со списком виджетов-игроков
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll_content = QWidget()
        self.scroll_layout = QVBoxLayout(self.scroll_content)
        self.loading_label = QLabel("Загрузка списка игроков...")
        self.loading_label.setStyleSheet("color: rgb(150, 150, 150);")
        self.loading_label.setVisible(False)
        self.scroll_layout.addWidget(self.loading_label)
        self.scroll_layout.addStretch()  # прижимает виджеты к верху
        self.scroll.setWidget(self.scroll_content)
        root.addWidget(self.scroll, 1)

        # Тёмная тема одним куском CSS — проще, чем настраивать каждый виджет
        self.setStyleSheet("""
            QMainWindow, QWidget { background-color: rgb(30, 30, 30); }
            QTextEdit {
                background-color: rgb(60, 60, 60); color: white;
                border: 1px solid rgb(100, 100, 100); border-radius: 5px;
                padding: 4px;
            }
            QPushButton {
                background-color: rgb(70, 70, 70); color: white;
                border-radius: 5px; padding: 8px;
            }
            QPushButton:hover { background-color: rgb(90, 90, 90); }
            QScrollArea { border: none; }
        """)

        # Состояние
        self.current_lobby_id = None
        self.current_members = []
        self.member_widgets = {}  # steamid64 -> MemberWidget
        self.last_clipboard_text = ""
        self.last_join_attempt = 0.0

        # Таймер 1: следим за буфером обмена (новый ID лобби → JoinLobby)
        self.clipboard_timer = QTimer(self)
        self.clipboard_timer.timeout.connect(self._check_clipboard)
        self.clipboard_timer.start(int(CLIPBOARD_CHECK_INTERVAL * 1000))

        # Таймер 2: опрашиваем список участников
        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll_members)
        self.poll_timer.start(int(POLL_INTERVAL * 1000))

        # Таймер 3: прокачиваем callback'и Steam — без этого не обновляются
        # лобби-данные и не приходят события входа в лобби
        self.callback_timer = QTimer(self)
        self.callback_timer.timeout.connect(lambda: steam_api.SteamAPI_RunCallbacks())
        self.callback_timer.start(100)

    def _check_clipboard(self):
        """При появлении в буфере новой ссылки на лобби — выходим из старого,
        входим в новый и запускаем опрос."""
        try:
            cur = QApplication.clipboard().text()
            if cur == self.last_clipboard_text:
                return  # ничего не изменилось
            self.last_clipboard_text = cur
            new_id_str = extract_lobby_id(cur)
            if not new_id_str:
                return
            new_id_int = int(new_id_str)
            if new_id_int == self.current_lobby_id:
                return  # та же ссылка — не дёргаем Steam

            if self.current_lobby_id is not None:
                self.steamworks.LeaveLobby(self.current_lobby_id)

            # JoinLobby асинхронный: сама лобби-дата появится только через
            # несколько секунд после RequestLobbyData
            self.steamworks.JoinLobby(new_id_int)
            self.steamworks.RequestLobbyData(new_id_int)

            self.current_lobby_id = new_id_int
            self.last_join_attempt = time.time()
            self.current_members = []
            self._clear_widgets()
            self.title_label.setText(f"Участники лобби: {new_id_str}")
            self.loading_label.setVisible(True)
        except Exception:
            # Молча — любая ошибка буфера обмена не должна ронять GUI
            pass

    def _clear_widgets(self):
        """Удаляет все виджеты игроков (при смене лобби или обновлении списка)."""
        for sid in list(self.member_widgets.keys()):
            w = self.member_widgets.pop(sid)
            self.scroll_layout.removeWidget(w)
            w.deleteLater()

    def _poll_members(self):
        """Вызывается по таймеру. Обновляет список виджетов под актуальный состав."""
        if self.current_lobby_id is None:
            return
        # Даём Steam время на вход в лобби и подгрузку данных
        if (time.time() - self.last_join_attempt) < JOIN_TIMEOUT:
            return

        new_members = get_lobby_members(
            self.steamworks, self.current_lobby_id, self.current_members
        )
        new_ids = {m["steamid64"] for m in new_members}

        # Убираем виджеты ушедших игроков
        for sid in list(self.member_widgets.keys()):
            if sid not in new_ids:
                w = self.member_widgets.pop(sid)
                self.scroll_layout.removeWidget(w)
                w.deleteLater()

        # Переставляем оставшиеся в порядке, в котором их вернул Steam.
        # Это дешевле, чем пересоздавать виджеты — не теряется фокус в поле ввода.
        for w in self.member_widgets.values():
            self.scroll_layout.removeWidget(w)

        for i, m in enumerate(new_members):
            sid = m["steamid64"]
            if sid not in self.member_widgets:
                self.member_widgets[sid] = MemberWidget(
                    m, save_note, self._copy_link
                )
            self.scroll_layout.insertWidget(i, self.member_widgets[sid])

        self.loading_label.setVisible(len(new_members) == 0)
        self.current_members = new_members

    def _copy_link(self, steamid64):
        """Callback из MemberWidget: скопировать ссылку на профиль в буфер."""
        QApplication.clipboard().setText(
            f"https://steamcommunity.com/profiles/{steamid64}"
        )
        self.status_label.setText("Ссылка скопирована!")
        QTimer.singleShot(2000, lambda: self.status_label.setText(""))

    def closeEvent(self, event):
        # При закрытии окна корректно выходим из лобби и выключаем Steam API
        if self.current_lobby_id is not None:
            self.steamworks.LeaveLobby(self.current_lobby_id)
        steam_api.SteamAPI_Shutdown()
        event.accept()


def main():
    # Инициализация Steam. Без работающего клиента и правильного AppID
    # (steam_appid.txt рядом с DLL) дальше идти нельзя.
    if not steam_api.SteamAPI_Init():
        print("[!] ОШИБКА: Не удалось инициализировать Steam API.")
        return

    try:
        steamworks = SteamWrapper()
    except RuntimeError as e:
        print(f"[!] ОШИБКА: {e}")
        steam_api.SteamAPI_Shutdown()
        return

    app = QApplication(sys.argv)
    win = MainWindow(steamworks)
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()