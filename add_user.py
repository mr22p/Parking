from getpass import getpass
from werkzeug.security import generate_password_hash
from app import connect

name = input("Login: ").strip()
password = getpass("Parol (yozganda ko'rinmaydi): ")
role = input("Rol (admin yoki guard): ").strip()

if not name or not password or role not in ("admin", "guard"):
    print("Xato: login, parol va rolni to'g'ri kiriting.")
else:
    c = connect()
    c.execute("INSERT OR REPLACE INTO users VALUES(?,?,?)",
              (name, generate_password_hash(password), role))
    c.commit()
    c.close()
    print("Saqlandi:", name)