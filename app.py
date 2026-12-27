import os
import uuid

from flask import Flask, render_template, request, session, redirect, url_for, flash, jsonify, abort
from flask_socketio import SocketIO, send, emit, join_room, leave_room
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import select, func
from sqlalchemy.orm import backref
from werkzeug.security import generate_password_hash, check_password_hash


app = Flask(__name__)
app.debug = True
app.config["SECRET_KEY"] = "Socket5196"
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///chat.db"
app.config["MAX_CONTENT_LENGTH"] = 5*1024*1024
AVATAR_DIR = os.path.join(app.static_folder, "avatars")
ALLOWED_EXT = {"png", "jfif", "webp", "gif", "jpg", "jpeg"}
DEFAULT_GROUP_AVATAR = "images/default_group_icon.svg"
DEFAULT_AVATAR = "images/default_avatar.svg"
REMOVED_REASONS = {"deleted_by_peer": "Чат удалён собеседником",
                   "self_deleted": "Чат удалён",
                   "left": "Вы покинули группу"}
os.makedirs(AVATAR_DIR, exist_ok=True)
app.secret_key = "SecretKey22814885242"
socketio = SocketIO(app)
db = SQLAlchemy(app)


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(50), nullable=False)
    password = db.Column(db.String(100), nullable=False)
    bio = db.Column(db.String(500), nullable=True)
    avatar_url = db.Column(db.String, nullable=True, default=DEFAULT_AVATAR)
    language = db.Column(db.String(10), nullable=False, default="ru")
    country = db.Column(db.String(50), nullable=False, default="Ukraine")
    created_at = db.Column(db.DateTime, server_default=db.func.now())

class Chat(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    type = db.Column(db.String(10), nullable=False) #private and group
    name = db.Column(db.String(100), nullable=True)
    created_at = db.Column(db.DateTime, server_default=db.func.now())
    avatar_url = db.Column(db.String, nullable=True, default=DEFAULT_GROUP_AVATAR)

    members = db.relationship("ChatMember", backref="chat", lazy=True)
    messages = db.relationship("Message", backref="chat", lazy=True)

class ChatMember(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    chat_id = db.Column(db.Integer, db.ForeignKey("chat.id"), nullable=False)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    user = db.relationship("User", foreign_keys=[user_id])
    joined_at = db.Column(db.DateTime, server_default=db.func.now())

class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    chat_id = db.Column(db.Integer, db.ForeignKey("chat.id"), nullable=False)
    sender_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    sender = db.relationship("User", foreign_keys=[sender_id])
    content = db.Column(db.Text, nullable=False)
    sent_at = db.Column(db.DateTime, server_default=db.func.now())


with app.app_context():
    db.create_all()

def save_avatar(file, prefix):
    if not file or not file.filename or "." not in file.filename:
        return None
    ext = file.filename.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_EXT:
        return None
    name = f"{prefix}_{uuid.uuid4().hex}.{ext}"
    file.save(os.path.join(AVATAR_DIR, name))
    return f"avatars/{name}"

def remove_avatar_file(rel_path):
    if rel_path and rel_path.startswith("avatars/"):
        path = os.path.join(app.static_folder, rel_path)
        if os.path.isfile(path):
            os.remove(path)

def get_group_or_404(chat_id):
    ChatMember.query.filter_by(chat_id=chat_id, user_id=session["user_id"]).first_or_404()
    chat = db.get_or_404(Chat, chat_id)
    if chat.type != "group":
        abort(404)
    return chat

def valid_username(username):
    allowed_symbols = "_.-"
    return (
        3 <= len(username) <= 50
        and all(char.isalnum() or char in allowed_symbols for char in username)
    )

def current_username():
    user = db.session.get(User, session["user_id"])
    return user.username if user else "Пользователь"

def post_system_message(chat_id, text, **extra):
    msg = Message(chat_id=chat_id, sender_id=None, content=text)
    db.session.add(msg)
    db.session.commit()
    socketio.emit(
        "system_message",
        {"content": text, "sent_at": msg.sent_at.isoformat(),**extra},
        room=f"chat_{chat_id}"
    )

@app.route("/", methods=["GET", "POST"])
def index():
    if not session.get("user_id"):
        return redirect(url_for("login"))
    user = db.get_or_404(User, session.get("user_id"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        if not valid_username(username):
            flash("Некорректное имя пользователя", "error")
            return redirect(url_for("index"))
        user.username = username
        user.bio = request.form.get("bio")
        file = request.files.get("avatar")
        if file and file.filename:
            new_avatar = save_avatar(file, f"user{user.id}")
            if new_avatar is None:
                flash("Неверный формат файла", "error")
                return redirect(url_for("index"))
            remove_avatar_file(user.avatar_url)
            user.avatar_url = new_avatar
        elif request.form.get("delete_avatar"):
            remove_avatar_file(user.avatar_url)
            user.avatar_url = DEFAULT_AVATAR
        db.session.commit()
        session["username"] = user.username
        session["avatar_url"] = user.avatar_url
        return redirect(url_for("index"))
    return render_template("index.html", user=user)

@app.route("/chats")
def chats():
    if not session.get("user_id"):
        return redirect(url_for("login"))
    reason = request.args.get("removed")
    if reason in REMOVED_REASONS:
        flash(REMOVED_REASONS[reason], "info")
        return redirect(url_for("chats"))
    uid = session["user_id"]
    last_msg = (
        select(func.max(Message.sent_at))
            .where(Message.chat_id == Chat.id)
            .correlate(Chat)
            .scalar_subquery()
    )
    user_chats = (db.session.query(Chat)
        .join(ChatMember)
        .filter(ChatMember.user_id == uid)
        .order_by(last_msg.desc())
        .all())
    chats_data = []
    for chat in user_chats:
        if chat.type == "private":
            other = ChatMember.query.filter(
                ChatMember.chat_id == chat.id,
                ChatMember.user_id != uid
            ).first()
            name = other.user.username  if other and other.user else "Неизвестный"
        else:
            name = chat.name
        chats_data.append({
            "chat": chat, #TODO Send icon
            "name": name,
            "members_count": len(chat.members),
            "type": chat.type
        })
    return render_template("chats.html", chats_data=chats_data)

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("register.html")
    elif request.method == "POST":
        username = request.form.get("username", "").strip()
        user_data = dict(request.form)
        if not username:
            flash("Введите имя пользователя", "error")
            return render_template("register.html", **user_data)
        if not valid_username(username):
            flash("Имя может содержать только буквы, цифры, _, . и - (от 3 до 50 символов)", "error")
            return render_template("register.html", **user_data)
        password = request.form["password"]
        if not password:
            flash("Придумайте пароль", "error")
            return render_template(
                "register.html",
                **user_data
            )
        elif not 8 <= len(password) <= 24:
            flash("Длина пароля должна быть от 8 до 24 символов", "error")
            return render_template(
                "register.html",
                **user_data
            )
        elif password != request.form["check-password"]:
            flash("Пароли не совпадают", "error")
            return render_template(
                "register.html",
                )
        password_hash = generate_password_hash(password)
        user = User(username=username, password=password_hash)

        db.session.add(user)
        db.session.commit()
        return redirect(url_for("login"))

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html")
    elif request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        user = User.query.filter_by(username=username).first()

        if user and check_password_hash(user.password, password):
            session["user_id"] = user.id
            session["username"] = user.username
            session["avatar_url"] = user.avatar_url
            return redirect(url_for("index"))
        else:
            flash("Неверный логин или пароль", "error")
            return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))

@app.route("/settings", methods=["GET", "POST"])
def settings():
    if not session.get("user_id"):
        return redirect(url_for("login"))
    user = db.get_or_404(User, session["user_id"])
    if request.method == "POST":
        language = request.form.get("language")
        country = request.form.get("country")
        if language in ["ru", "uk", "en"]:
            user.language = language
        if country in ["Ukraine", "Poland", "Germany", "United States", "United Kingdom"]:
            user.country = country
        db.session.commit()
        return redirect(url_for("settings"))
    return render_template("settings.html", user=user)

@app.route("/chat/new")
def new_chat():
    if not session.get("user_id"):
        return redirect(url_for("login"))
    return render_template("new_chat.html")

@app.route("/chat/<int:chat_id>")
def chat_view(chat_id):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    member = ChatMember.query.filter_by(chat_id=chat_id, user_id=session["user_id"]).first_or_404()
    chat = Chat.query.get_or_404(chat_id)
    messages = Message.query.filter_by(chat_id=chat_id).order_by(Message.sent_at).all()
    chat_display_name = chat.name
    if chat.type == "private":
        other = ChatMember.query.filter(ChatMember.chat_id == chat_id, ChatMember.user_id != session["user_id"]).first()
        if other and other.user:
            chat_display_name = other.user.username
    return render_template("chatview.html", chat=chat, messages=messages, chat_display_name=chat_display_name)

@socketio.on('connect')
def on_connect():
    uid = session.get("user_id")
    if not uid:
        return False
    join_room(f"user_{uid}")

@socketio.on('join')
def on_join(data):
    chat_id = data["chat_id"]
    member = ChatMember.query.filter_by(chat_id=chat_id, user_id=session["user_id"]).first()
    if not member:
        return
    join_room(f"chat_{chat_id}")
    emit("system", {'text':"Пользователь присоединился к чату"}, room=f"chat_{chat_id}")

@socketio.on('message')
def handle_message(data):
    chat_id = data["chat_id"]
    content = data["content"]
    member = ChatMember.query.filter_by(chat_id=chat_id, user_id=session["user_id"]).first()
    if not member:
        return
    msg = Message(chat_id=chat_id, sender_id=session["user_id"], content=content)
    db.session.add(msg)
    db.session.commit()
    emit(
        "message", {
        'content':content,
        'sender':session["username"],
        'sender_id': msg.sender_id,
        'sent_at':msg.sent_at.isoformat()
        }, room=f"chat_{chat_id}")

@app.route("/chat/private/<int:target_user_id>", methods=["POST"])
def open_private_chat(target_user_id):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    uid = session["user_id"]
    existing = db.session.query(Chat).join(ChatMember).filter(
        Chat.type == "private",
        ChatMember.user_id == uid
    ).filter(Chat.id.in_(
        db.session.query(ChatMember.chat_id).filter_by(user_id=target_user_id)
    )).first()
    if existing:
        return redirect(url_for("chat_view", chat_id=existing.id))
    chat = Chat(type="private")
    db.session.add(chat)
    db.session.flush()
    db.session.add(ChatMember(chat_id=chat.id, user_id=uid))
    db.session.add(ChatMember(chat_id=chat.id, user_id=target_user_id))
    db.session.commit()
    return redirect(url_for("chat_view", chat_id=chat.id))

@app.route("/chat/group", methods=["POST"])
def create_group():
    if not session.get("user_id"):
        return redirect(url_for("login"))
    name = request.form.get("name", "Группа")
    member_ids = request.form.getlist("members")
    chat = Chat(type="group", name=name)
    db.session.add(chat)
    db.session.flush()
    all_members = set(member_ids) | {session["user_id"]}
    for uid in all_members:
        db.session.add(ChatMember(chat_id=chat.id, user_id=int(uid)))
    db.session.commit()
    return redirect(url_for("chat_view", chat_id=chat.id))

@app.route("/api/users/search")
def search_users():
    if not session.get("user_id"):
        return jsonify([]), 401
    q = request.args.get("q", "").strip()
    if len(q) < 3:
        return jsonify([])
    users = User.query.filter(
        User.username.ilike(f"{q}%"),
        User.id != session["user_id"]
    ).limit(10).all()
    return jsonify([{"id": u.id, "username": u.username} for u in users])

@app.route("/chat/<int:chat_id>/avatar", methods=["POST"])
def set_group_avatar(chat_id):
    if not session.get("user_id"):
        return redirect(url_for("login"))

    chat = get_group_or_404(chat_id)

    file = request.files.get("avatar")
    new_avatar = save_avatar(file, f"group{chat_id}")

    if new_avatar is None:
        flash("Неверный формат файла или файл не выбран", "error")
        return redirect(url_for("chat_view", chat_id=chat_id))

    remove_avatar_file(chat.avatar_url)
    chat.avatar_url = new_avatar

    db.session.commit()

    flash("Аватар группы успешно изменён", "success")
    return redirect(url_for("chat_view", chat_id=chat_id))

@app.route("/chat/<int:chat_id>/avatar/delete", methods=["POST"])
def delete_group_avatar(chat_id):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    chat = get_group_or_404(chat_id)
    remove_avatar_file(chat.avatar_url)
    chat.avatar_url = DEFAULT_GROUP_AVATAR
    db.session.commit()
    flash("Аватар группы удалён", "success")
    return redirect(url_for("chat_view", chat_id=chat_id))

@app.route("/chat/<int:chat_id>/rename", methods=["POST"])
def rename_group(chat_id):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    chat = get_group_or_404(chat_id)
    name = (request.form.get("name") or "").strip()
    if not 1 <= len(name) <= 100:
        flash("Название группы должно быть в пределах от 1 до 100 символов", "error")
        return redirect(url_for("chat_view", chat_id=chat_id))
    if name != chat.name:
        chat.name = name
        db.session.commit()
        post_system_message(
            chat_id,
            f"{current_username()} изменил(а) название группы на «{name}»",
            name=name
        )
    flash("Название группы изменено", "success")
    return redirect(url_for("chat_view", chat_id=chat_id))

@app.route("/chat/<int:chat_id>/delete", methods=["POST"])
def delete_group(chat_id):
    if not session.get("user_id"):
        return redirect(url_for("login"))
    uid = session.get("user_id")
    ChatMember.query.filter_by(chat_id=chat_id, user_id=uid).first_or_404()
    chat = db.get_or_404(Chat, chat_id)
    member_ids = [m.user_id for m in chat.members]
    username = current_username()
    chat_type = chat.type
    if chat_type == "private":
        destroy = True
        notify = {m:("self_deleted" if m == uid else "deleted_by_peer") for m in member_ids}
        flash("Чат удалён", "success")
    else:
        ChatMember.query.filter_by(chat_id=chat_id, user_id=uid).delete()
        db.session.flush()
        destroy = ChatMember.query.filter_by(chat_id=chat_id).count() == 0
        notify = {uid: "left"}
        flash("Вы покинули группу", "success")
    if destroy:
        if chat.type == "group":
            remove_avatar_file(chat.avatar_url)
        Message.query.filter_by(chat_id=chat_id).delete()
        ChatMember.query.filter_by(chat_id=chat_id).delete()
        db.session.delete(chat)
    db.session.commit()
    if chat_type == "group" and not destroy:
        post_system_message(
            chat_id,
            f"{username} покинул(а) группу"
        )
    for user_id, reason in notify.items():
        socketio.emit("chat_removed", {"chat_id":chat_id, "reason": reason}, room=f"user_{user_id}")
    return redirect(url_for("chats"))

@app.errorhandler(413)
def file_too_large(error):
    flash("Файл слишком большой (максимум 5 МБ)", "error")
    return redirect(request.referrer or url_for("chats"))


if __name__ == "__main__":
    socketio.run(app, allow_unsafe_werkzeug=True)