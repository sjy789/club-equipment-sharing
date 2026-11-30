from pathlib import Path

root = Path(__file__).resolve().parent.parent
for path in [root / "templates/base.html", root / "templates/accounts/login.html", root / "templates/workspace/base.html", root / "templates/workspace/account.html"]:
    value = path.read_text(encoding="utf-8")
    value = value.replace("LABSHARE", "CLUBSHARE").replace("实验室设备借用系统", "社团共享物品管理").replace("实验室", "社团").replace("设备管理员", "社团管理员").replace("每一件设备", "每一件物品").replace("SHARED TOOLS", "SHARED GOODS")
    path.write_text(value, encoding="utf-8")
for path in [root / "accounts/tests.py", root / "accounts/management/commands/seed_demo.py"]:
    value = path.read_text(encoding="utf-8").replace("User.Role.STUDENT", "User.Role.MEMBER").replace("设备管理员", "社团管理员").replace("实验室管理员", "社团管理员")
    path.write_text(value, encoding="utf-8")
