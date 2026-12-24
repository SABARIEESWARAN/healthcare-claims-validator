"""Create a user or reset a password: python scripts/manage_users.py NAME ROLE"""
import getpass, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import store
from app.auth import ROLES, hash_password

if len(sys.argv) != 3 or sys.argv[2] not in ROLES:
    sys.exit(f"usage: manage_users.py NAME {{{'|'.join(sorted(ROLES))}}}")
store.init_db()
store.set_user(sys.argv[1], hash_password(getpass.getpass()), sys.argv[2])
print("saved")
