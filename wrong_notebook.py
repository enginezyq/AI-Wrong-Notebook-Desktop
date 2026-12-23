import sys, os, json, base64, sqlite3, shutil, mimetypes
from datetime import datetime
from pathlib import Path

import requests
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QTextEdit, QLabel, QFileDialog, QListWidget,
    QMessageBox
)
from PyQt5.QtCore import Qt

try:
    import cv2
except Exception:
    cv2 = None

APP_DIR = Path(os.getenv("APPDATA") or Path.home()) / "AIWrongNotebook"
APP_DIR.mkdir(parents=True, exist_ok=True)
IMG_DIR = APP_DIR / "images"
IMG_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = APP_DIR / "wrong_notebook.db"


def load_config():
    cfg = {
        "vision_base_url": os.getenv("VISION_BASE_URL", ""),
        "vision_api_key": os.getenv("VISION_API_KEY", ""),
        "vision_model": os.getenv("VISION_MODEL", ""),
        "text_base_url": os.getenv("TEXT_BASE_URL", ""),
        "text_api_key": os.getenv("TEXT_API_KEY", ""),
        "text_model": os.getenv("TEXT_MODEL", ""),
    }
    candidates = [
        Path.cwd() / "config.json",
        Path(sys.executable).parent / "config.json",
        APP_DIR / "config.json",
    ]
    for p in candidates:
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                for k, v in data.items():
                    if isinstance(v, str) and v.strip():
                        cfg[k] = v.strip()
            except Exception as e:
                print("读取 config.json 失败:", e)
            break
    return cfg


def chat(prefix, messages, temperature=0.2):
    cfg = load_config()
    base = cfg.get(f"{prefix}_base_url", "").strip()
    key = cfg.get(f"{prefix}_api_key", "").strip()
    model = cfg.get(f"{prefix}_model", "").strip()

    if not base or not key or not model:
        raise RuntimeError(
            f"缺少 {prefix} 配置。请在 exe 同目录放 config.json，填写 "
            f"{prefix}_base_url / {prefix}_api_key / {prefix}_model"
        )

    endpoint = base.rstrip("/")
    if not endpoint.endswith("/chat/completions"):
        endpoint += "/chat/completions"

    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
    }
    resp = requests.post(endpoint, headers=headers, json=payload, timeout=180)
    resp.raise_for_status()
    data = resp.json()
    return data["choices"][0]["message"]["content"]


def extract_json(text):
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    try:
        return json.loads(text)
    except Exception:
        pass

    starts = [i for i in (text.find("{"), text.find("[")) if i != -1]
    ends = [i for i in (text.rfind("}"), text.rfind("]")) if i != -1]
    if starts and ends:
        candidate = text[min(starts):max(ends) + 1]
        return json.loads(candidate)

    raise ValueError("无法从 AI 返回内容中提取 JSON")


def format_exercises(raw):
    if not raw or raw == "[]":
        return "尚未生成举一反三练习"
    try:
        arr = json.loads(raw)
    except Exception:
        return raw

    out = []
    for i, ex in enumerate(arr, 1):
        if isinstance(ex, dict):
            out.append(
                f"【变式 {i}】{ex.get('question', '')}\n"
                f"答案：{ex.get('answer', '')}\n"
                f"解析：{ex.get('analysis', '')}\n"
            )
        else:
            out.append(str(ex))
    return "\n".join(out)


class WrongNotebook(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("AI 错题本 · 拍照解析 · 举一反三")
        self.resize(1150, 720)

        self.conn = sqlite3.connect(str(DB_PATH))
        self.init_db()
        self.init_ui()
        self.refresh_list()

    def init_db(self):
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS mistakes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                image_path TEXT,
                subject TEXT,
                stem TEXT,
                answer TEXT,
                analysis TEXT,
                error_reason TEXT,
                knowledge_tags TEXT,
                created_at TEXT,
                exercises TEXT
            )
        """)
        self.conn.commit()

    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QHBoxLayout(central)

        self.list_widget = QListWidget()
        self.list_widget.itemClicked.connect(self.load_mistake)
        main_layout.addWidget(self.list_widget, 1)

        right = QWidget()
        right_layout = QVBoxLayout(right)

        btn_layout = QHBoxLayout()
        self.btn_camera = QPushButton("📷 摄像头拍照")
        self.btn_camera.clicked.connect(self.take_photo)
        self.btn_upload = QPushButton("🖼 选择图片")
        self.btn_upload.clicked.connect(self.choose_image)
        self.btn_generate = QPushButton("🧠 举一反三")
        self.btn_generate.clicked.connect(self.generate_exercises)

        btn_layout.addWidget(self.btn_camera)
        btn_layout.addWidget(self.btn_upload)
        btn_layout.addWidget(self.btn_generate)
        right_layout.addLayout(btn_layout)

        self.info_label = QLabel("请拍照或选择题目图片；左侧可查看已保存错题。")
        self.info_label.setWordWrap(True)
        right_layout.addWidget(self.info_label)

        self.detail_text = QTextEdit()
        self.detail_text.setReadOnly(True)
        right_layout.addWidget(self.detail_text, 2)

        self.exercise_text = QTextEdit()
        self.exercise_text.setPlaceholderText("举一反三生成的变式题会显示在这里...")
        right_layout.addWidget(self.exercise_text, 1)

        main_layout.addWidget(right, 2)

    def refresh_list(self):
        self.list_widget.clear()
        cur = self.conn.execute(
            "SELECT id, subject, stem FROM mistakes ORDER BY id DESC"
        )
        for mid, subject, stem in cur:
            item_text = f"[{mid}] {subject or '未知科目'} | {(stem or '')[:40]}..."
            self.list_widget.addItem(item_text)
            item = self.list_widget.item(self.list_widget.count() - 1)
            item.setData(Qt.UserRole, mid)

    def load_mistake(self, item):
        mid = item.data(Qt.UserRole)
        self.show_mistake(mid)

    def show_mistake(self, mid):
        row = self.conn.execute(
            """SELECT subject, stem, answer, analysis, error_reason,
                      knowledge_tags, exercises
               FROM mistakes WHERE id=?""", (mid,)
        ).fetchone()
        if not row:
            return

        subject, stem, answer, analysis, reason, tags, exercises = row
        self.detail_text.setPlainText(
            f"学科：{subject or '未知'}\n\n"
            f"题干：\n{stem or ''}\n\n"
            f"答案：\n{answer or ''}\n\n"
            f"解析：\n{analysis or ''}\n\n"
            f"错因：\n{reason or '未分析'}\n\n"
            f"知识点：\n{tags or ''}"
        )
        self.exercise_text.setPlainText(format_exercises(exercises))

    def choose_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择题目图片", "", "Images (*.png *.jpg *.jpeg *.bmp)"
        )
        if path:
            self.process_image(path)

    def take_photo(self):
        if cv2 is None:
            QMessageBox.warning(self, "提示", "未安装 opencv-python，无法使用摄像头。请改用“选择图片”。")
            return

        cap = cv2.VideoCapture(0)
        if not cap.isOpened():
            QMessageBox.warning(self, "提示", "摄像头打开失败，请检查权限或改用“选择图片”。")
            return

        QMessageBox.information(self, "拍照", "摄像头窗口打开后：按 s 拍照，按 q 取消。")
        tmp_path = APP_DIR / "capture.jpg"
        saved = False

        while True:
            ok, frame = cap.read()
            if not ok:
                break
            cv2.imshow("摄像头 - 按 s 拍照，q 取消", frame)
            key = cv2.waitKey(1) & 0xFF
            if key == ord("s"):
                cv2.imwrite(str(tmp_path), frame)
                saved = True
                break
            if key == ord("q"):
                break

        cap.release()
        cv2.destroyAllWindows()

        if saved:
            self.process_image(str(tmp_path))

    def process_image(self, path):
        if not path:
            return

        dest = IMG_DIR / f"{datetime.now().strftime('%Y%m%d%H%M%S')}_{Path(path).name}"
        shutil.copy2(path, dest)

        mime = mimetypes.guess_type(str(dest))[0] or "image/jpeg"
        b64 = base64.b64encode(dest.read_bytes()).decode()

        self.info_label.setText("AI 正在识别题目，请稍候...")
        QApplication.processEvents()

        prompt = """你是一个错题解析专家。请分析这张题目图片，严格按以下 JSON 格式返回，不要输出任何额外文字：
{
  "subject": "学科",
  "stem": "完整题干，公式可用 LaTeX",
  "answer": "正确答案",
  "analysis": "详细解析，分步骤",
  "error_reason": "学生可能的错因，推断即可",
  "knowledge_tags": ["知识点1", "知识点2"]
}"""

        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
            ]
        }]

        try:
            content = chat("vision", messages, temperature=0.2)
            result = extract_json(content)
            if not isinstance(result, dict):
                raise ValueError("AI 返回不是 JSON 对象")
        except Exception as e:
            QMessageBox.warning(self, "解析失败", str(e))
            self.info_label.setText("解析失败，请检查 config.json 或换一个视觉模型。")
            return

        tags = result.get("knowledge_tags", [])
        if isinstance(tags, list):
            tags = json.dumps(tags, ensure_ascii=False)

        cur = self.conn.execute("""
            INSERT INTO mistakes (
                image_path, subject, stem, answer, analysis,
                error_reason, knowledge_tags, created_at, exercises
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            str(dest),
            result.get("subject", ""),
            result.get("stem", ""),
            result.get("answer", ""),
            result.get("analysis", ""),
            result.get("error_reason", ""),
            tags,
            datetime.now().isoformat(),
            "[]"
        ))
        self.conn.commit()

        self.refresh_list()
        self.info_label.setText("已保存到错题本。")
        self.show_mistake(cur.lastrowid)

    def generate_exercises(self):
        item = self.list_widget.currentItem()
        if not item:
            QMessageBox.information(self, "提示", "请先在左侧选择一道错题。")
            return

        mid = item.data(Qt.UserRole)
        row = self.conn.execute(
            "SELECT stem, answer, knowledge_tags FROM mistakes WHERE id=?", (mid,)
        ).fetchone()
        if not row:
            return

        stem, answer, tags = row
        prompt = f"""你是一位经验丰富的老师。基于下面这道错题，为小学/初中孩子生成 3 道“举一反三”的变式练习题。

原题题干：{stem}
原题答案：{answer}
知识点：{tags}

要求：
1. 同知识点、同核心方法，但改变数字、情境或设问角度。
2. 难度梯度：第1题与原题持平；第2题增加一个干扰条件；第3题改变设问方式或综合运用。
3. 每道题附答案和简要解析。
4. 用 JSON 数组返回：[{{"question":"...","answer":"...","analysis":"..."}}]"""

        messages = [{"role": "user", "content": prompt}]

        try:
            content = chat("text", messages, temperature=0.7)
            exercises = extract_json(content)
            if isinstance(exercises, dict):
                exercises = exercises.get("exercises", [])
            if not isinstance(exercises, list):
                raise ValueError("举一反三返回格式不是数组")
        except Exception as e:
            QMessageBox.warning(self, "生成失败", str(e))
            return

        self.exercise_text.setPlainText(
            format_exercises(json.dumps(exercises, ensure_ascii=False))
        )

        self.conn.execute(
            "UPDATE mistakes SET exercises=? WHERE id=?",
            (json.dumps(exercises, ensure_ascii=False), mid)
        )
        self.conn.commit()

    def closeEvent(self, event):
        try:
            self.conn.close()
        except Exception:
            pass
        event.accept()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = WrongNotebook()
    win.show()
    sys.exit(app.exec_())