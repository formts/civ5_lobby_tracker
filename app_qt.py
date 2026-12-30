import time
import os
import sys
import ctypes
import re

from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QPushButton, QScrollArea, QTextEdit
)
from PyQt5.QtCore import QTimer, Qt

script_dir = os.path.dirname(os.path.abspath(__file__))
os.chdir(script_dir)
if hasattr(os, "add_dll_directory"):
    os.add_dll_directory(script_dir)
try:
    ctypes.windll.kernel32.SetDllDirectoryW(script_dir)
except AttributeError:
    pass

NOTES_DIR = os.path.join(script_dir, "players")
os.makedirs(NOTES_DIR, exist_ok=True)

dll_path = os.path.join(script_dir, "steam_api64.dll")
if not os.path.exists(dll_path):
    print(f"ОШИБКА: Файл {dll_path} не найден в папке со скриптом!")
    sys.exit(1)

try:
    steam_api = ctypes.CDLL(dll_path)
except OSError as e:
    print(f"ОШИБКА: Не удалось загрузить steam_api64.dll: {e}")
    sys.exit(1)

# --- Базовые функции ---
steam_api.SteamAPI_Init.argtypes = []
steam_api.SteamAPI_Init.restype = ctypes.c_bool
steam_api.SteamAPI_RunCallbacks.argtypes = []
steam_api.SteamAPI_RunCallbacks.restype = None
steam_api.SteamAPI_Shutdown.argtypes = []
steam_api.SteamAPI_Shutdown.restype = None

steam_api.SteamClient.argtypes = []
steam_api.SteamClient.restype = ctypes.c_void_p

steam_api.SteamAPI_GetHSteamUser.argtypes = []
steam_api.SteamAPI_GetHSteamUser.restype = ctypes.c_uint32
steam_api.SteamAPI_GetHSteamPipe.argtypes = []
steam_api.SteamAPI_GetHSteamPipe.restype = ctypes.c_uint32

# --- Получение интерфейсов через ISteamClient ---
steam_api.SteamAPI_ISteamClient_GetISteamMatchmaking.argtypes = [
    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p
]
steam_api.SteamAPI_ISteamClient_GetISteamMatchmaking.restype = ctypes.c_void_p

steam_api.SteamAPI_ISteamClient_GetISteamFriends.argtypes = [
    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p
]
steam_api.SteamAPI_ISteamClient_GetISteamFriends.restype = ctypes.c_void_p

# --- Методы Matchmaking (только рабочие) ---
steam_api.SteamAPI_ISteamMatchmaking_JoinLobby.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
steam_api.SteamAPI_ISteamMatchmaking_JoinLobby.restype = ctypes.c_uint64
steam_api.SteamAPI_ISteamMatchmaking_LeaveLobby.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
steam_api.SteamAPI_ISteamMatchmaking_LeaveLobby.restype = None
steam_api.SteamAPI_ISteamMatchmaking_RequestLobbyData.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
steam_api.SteamAPI_ISteamMatchmaking_RequestLobbyData.restype = ctypes.c_bool

steam_api.SteamAPI_ISteamMatchmaking_GetNumLobbyMembers.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
steam_api.SteamAPI_ISteamMatchmaking_GetNumLobbyMembers.restype = ctypes.c_int

steam_api.SteamAPI_ISteamMatchmaking_GetLobbyOwner.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
steam_api.SteamAPI_ISteamMatchmaking_GetLobbyOwner.restype = ctypes.c_uint64

steam_api.SteamAPI_ISteamMatchmaking_GetLobbyData.argtypes = [
    ctypes.c_void_p, ctypes.c_uint64, ctypes.c_char_p
]
steam_api.SteamAPI_ISteamMatchmaking_GetLobbyData.restype = ctypes.c_char_p


class SteamWrapper:
    def __init__(self):
        client = steam_api.SteamClient()
        if not client:
            raise RuntimeError("SteamClient() вернул NULL — Steam API не инициализирован")

        pipe = steam_api.SteamAPI_GetHSteamPipe()
        user = steam_api.SteamAPI_GetHSteamUser()

        # Matchmaking — только v009 даёт рабочий указатель на этой DLL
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

        # Friends — интерфейс получаем для возможных будущих нужд,
        # но методы GetFriendPersonaName / GetPersonaName в этой DLL не работают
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
        return steam_api.SteamAPI_ISteamMatchmaking_GetLobbyData(
            self.matchmaking, lobby_id, key
        )


POLL_INTERVAL = 2.0
CLIPBOARD_CHECK_INTERVAL = 1.0
JOIN_TIMEOUT = 10.0


def extract_lobby_id(text):
    if not text:
        return None
    m = re.search(r"steam://joinlobby/8930/(\d+)", text)
    if m:
        return m.group(1)
    m = re.search(r"^\s*(\d{15,20})\s*$", text)
    return m.group(1) if m else None


def load_note(steamid64):
    fp = os.path.join(NOTES_DIR, f"{steamid64}.txt")
    if os.path.exists(fp):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                return f.read()
        except Exception:
            pass
    return ""


def save_note(steamid64, text):
    fp = os.path.join(NOTES_DIR, f"{steamid64}.txt")
    try:
        with open(fp, "w", encoding="utf-8") as f:
            f.write(text)
    except Exception as e:
        print(f"[!] Ошибка сохранения: {e}")


def parse_members_string(text):
    """Парсит строку вида 'Name@SteamID, Name@SteamID, ...' -> [(name, steamid), ...]"""
    result = []
    for entry in text.split(","):
        entry = entry.strip()
        if not entry or "@" not in entry:
            continue
        name, sid = entry.rsplit("@", 1)
        name = name.strip()
        sid = sid.strip()
        if not (sid.isdigit() and 17 <= len(sid) <= 20):
            continue
        result.append((name, sid))
    return result


def get_lobby_members(steamworks, lobby_id, current_members):
    """Возвращает список участников. Использует 'Members'/'members' из лобби-данных,
    потому что GetLobbyMemberByIndex в этой DLL не работает (возвращает 0)."""
    members = []
    try:
        data_bytes = None
        for key in (b"Members", b"members"):
            try:
                d = steamworks.GetLobbyData(lobby_id, key)
                if d:
                    data_bytes = d
                    break
            except Exception:
                continue

        if not data_bytes:
            # В лобби-данных участников ещё нет; fallback — хост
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
                # Обновляем имя, если в данных оно свежее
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
    def __init__(self, member_data, on_save, on_link_click):
        super().__init__()
        self.member_data = member_data
        self.on_save = on_save
        self.on_link_click = on_link_click

        layout = QHBoxLayout(self)
        layout.setContentsMargins(5, 5, 5, 5)

        left = QVBoxLayout()

        url = f"https://steamcommunity.com/profiles/{member_data['steamid64']}"
        self.link_label = QLabel(f"{url} - {member_data['name']}")
        self.link_label.setStyleSheet("color: rgb(200, 220, 255);")
        self.link_label.setCursor(Qt.PointingHandCursor)
        self.link_label.mousePressEvent = lambda e: self.on_link_click(member_data["steamid64"])
        left.addWidget(self.link_label)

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
        self.member_data["note"] = self.note_edit.toPlainText()

    def _save_clicked(self):
        self.on_save(self.member_data["steamid64"], self.member_data["note"])
        self.save_btn.setStyleSheet("background-color: rgb(50, 200, 50);")
        QTimer.singleShot(1000, lambda: self.save_btn.setStyleSheet(""))


class MainWindow(QMainWindow):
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

        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: rgb(50, 255, 50);")
        root.addWidget(self.status_label)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll_content = QWidget()
        self.scroll_layout = QVBoxLayout(self.scroll_content)
        self.loading_label = QLabel("Загрузка списка игроков...")
        self.loading_label.setStyleSheet("color: rgb(150, 150, 150);")
        self.loading_label.setVisible(False)
        self.scroll_layout.addWidget(self.loading_label)
        self.scroll_layout.addStretch()
        self.scroll.setWidget(self.scroll_content)
        root.addWidget(self.scroll, 1)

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

        self.current_lobby_id = None
        self.current_members = []
        self.member_widgets = {}
        self.last_clipboard_text = ""
        self.last_join_attempt = 0.0

        self.clipboard_timer = QTimer(self)
        self.clipboard_timer.timeout.connect(self._check_clipboard)
        self.clipboard_timer.start(int(CLIPBOARD_CHECK_INTERVAL * 1000))

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self._poll_members)
        self.poll_timer.start(int(POLL_INTERVAL * 1000))

        self.callback_timer = QTimer(self)
        self.callback_timer.timeout.connect(lambda: steam_api.SteamAPI_RunCallbacks())
        self.callback_timer.start(100)

    def _check_clipboard(self):
        try:
            cur = QApplication.clipboard().text()
            if cur == self.last_clipboard_text:
                return
            self.last_clipboard_text = cur
            new_id_str = extract_lobby_id(cur)
            if not new_id_str:
                return
            new_id_int = int(new_id_str)
            if new_id_int == self.current_lobby_id:
                return

            if self.current_lobby_id is not None:
                self.steamworks.LeaveLobby(self.current_lobby_id)

            self.steamworks.JoinLobby(new_id_int)
            self.steamworks.RequestLobbyData(new_id_int)

            self.current_lobby_id = new_id_int
            self.last_join_attempt = time.time()
            self.current_members = []
            self._clear_widgets()
            self.title_label.setText(f"Участники лобби: {new_id_str}")
            self.loading_label.setVisible(True)
        except Exception:
            pass

    def _clear_widgets(self):
        for sid in list(self.member_widgets.keys()):
            w = self.member_widgets.pop(sid)
            self.scroll_layout.removeWidget(w)
            w.deleteLater()

    def _poll_members(self):
        if self.current_lobby_id is None:
            return
        if (time.time() - self.last_join_attempt) < JOIN_TIMEOUT:
            return

        new_members = get_lobby_members(
            self.steamworks, self.current_lobby_id, self.current_members
        )
        new_ids = {m["steamid64"] for m in new_members}

        for sid in list(self.member_widgets.keys()):
            if sid not in new_ids:
                w = self.member_widgets.pop(sid)
                self.scroll_layout.removeWidget(w)
                w.deleteLater()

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
        QApplication.clipboard().setText(
            f"https://steamcommunity.com/profiles/{steamid64}"
        )
        self.status_label.setText("Ссылка скопирована!")
        QTimer.singleShot(2000, lambda: self.status_label.setText(""))

    def closeEvent(self, event):
        if self.current_lobby_id is not None:
            self.steamworks.LeaveLobby(self.current_lobby_id)
        steam_api.SteamAPI_Shutdown()
        event.accept()


def main():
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