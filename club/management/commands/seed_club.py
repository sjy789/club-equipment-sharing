import io
import secrets
from datetime import datetime, time, timedelta
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.utils import timezone
from PIL import Image, ImageDraw

from accounts.models import User
from club import services as s
from club.jobs import process_jobs
from club.models import Accessory, Booking, Category, Fault, Item, Rule, Tag


def demo_photo(code):
    image = Image.new("RGB", (800, 500), "#e6f4f5")
    draw = ImageDraw.Draw(image)
    draw.rectangle((60, 60, 740, 440), outline="#19adc5", width=4)
    draw.text((100, 180), f"CLUBSHARE / DEMO INSPECTION\n\n{code}\n\nSample only - upload actual item photos when borrowing.", fill="#246573")
    output = io.BytesIO()
    image.save(output, "JPEG")
    return SimpleUploadedFile("demo.jpg", output.getvalue(), content_type="image/jpeg")


class Command(BaseCommand):
    help = "Add repeatable club demo data without clearing or overwriting existing business data."

    def handle(self, *args, **options):
        call_command("seed_demo", stdout=self.stdout)
        User.objects.filter(username="manager", display_name="实验室管理员").update(display_name="社团管理员")
        users = [User.objects.get(username="student")]
        for username, name in [("member2", "许同学"), ("member3", "陈同学"), ("member4", "周同学")]:
            user, created = User.objects.get_or_create(username=username, defaults={"display_name": name, "role": "member"})
            if created:
                password = secrets.token_urlsafe(12)
                user.set_password(password)
                user.save()
                self.stdout.write(f"{username}: {password}")
            users.append(user)
        admin = User.objects.get(username="manager")
        Rule.objects.get_or_create(pk=1)
        definitions = [
            ("camera", "相机与拍摄设备", [("CAM-001", "社团活动相机 A", "Sony", "A6400"), ("CAM-002", "社团活动相机 B", "Sony", "A6400"), ("CAM-003", "摄影备用相机", "Canon", "R50"), ("CAM-004", "维修中的旧相机", "Canon", "M50"), ("LEN-001", "定焦镜头", "Sony", "E35"), ("TRI-001", "便携三脚架", "Benro", "T600")]),
            ("music", "乐器与演出设备", [("GUI-001", "木吉他 A", "Yamaha", "F310"), ("GUI-002", "木吉他 B", "Yamaha", "F310"), ("KEY-001", "便携电子琴", "Casio", "CT-S300")]),
            ("audio", "音响设备", [("AUD-001", "活动音箱 A", "JBL", "EON"), ("AUD-002", "活动音箱 B", "JBL", "EON"), ("MIC-001", "无线麦克风", "Shure", "BLX"), ("MIX-001", "小型调音台", "Yamaha", "MG06")]),
            ("games", "桌游与棋类", [("GAM-001", "社团桌游套装", "共享", "经典版"), ("CHS-001", "围棋套装", "共享", "标准版")]),
            ("sports", "球类与体育设备", [("BALL-001", "比赛篮球 A", "Spalding", "7号"), ("BALL-002", "比赛篮球 B", "Spalding", "7号"), ("RAC-001", "羽毛球拍 A", "Victor", "入门款"), ("RAC-002", "羽毛球拍 B", "Victor", "入门款"), ("BALL-003", "停用旧足球", "共享", "5号")]),
        ]
        items = {}
        for code, name, values in definitions:
            category, _ = Category.objects.get_or_create(code=code, defaults={"name": name})
            for item_code, item_name, brand, model in values:
                simple = code in {"games", "sports"}
                state = "repair" if item_code == "CAM-004" else "retired" if item_code == "BALL-003" else "normal"
                item, created = Item.objects.get_or_create(code=item_code, defaults={"name": item_name, "category": category,
                    "brand": brand, "model": model, "location": f"社团活动室 · {name}储物区", "status": state,
                    "bookable": state != "retired", "approval_mode": "simple" if simple else "full",
                    "inspection_mode": "simple" if simple else "full", "description": "请提前核对附件，使用后清洁整理，按预约时间交接。",
                    "parameters": "每件实物独立管理；完整检查物品需留存借出与归还照片。"})
                if created:
                    accessory = [("电池", 2), ("充电器", 1)] if item_code.startswith("CAM") else [("连接线", 1)] if code in {"audio", "music"} else [("收纳袋", 1)]
                    for accessory_name, qty in accessory:
                        Accessory.objects.create(item=item, name=accessory_name, quantity=qty)
                    tag, _ = Tag.objects.get_or_create(name={"camera": "便携", "music": "适合演出", "audio": "活动现场", "games": "室内活动", "sports": "户外活动"}[code])
                    item.tags.add(tag)
                items[item_code] = item
        for a, b in [("CAM-001", "CAM-002"), ("GUI-001", "GUI-002"), ("AUD-001", "AUD-002"), ("BALL-001", "BALL-002"), ("RAC-001", "RAC-002")]:
            items[a].substitutes.add(items[b])
        today = timezone.localdate()
        def at(days, hour, minute=0):
            return timezone.make_aware(datetime.combine(today + timedelta(days=days), time(hour, minute)))

        def create(key, owner, codes, start, end, mode="pending", substitute=False):
            if Booking.objects.filter(demo_key=key).exists():
                return Booking.objects.get(demo_key=key)
            initial = start - timedelta(hours=2)
            with patch("club.services.clock", return_value=initial):
                data = s.canonical([{"item": items[c].pk, "substitute": substitute} for c in codes],
                    [{"start": start, "end": end}], int((end - start).total_seconds() / 60))
                b = Booking.objects.filter(owner=owner, purpose="[演示] " + key, demo_key__isnull=True).first()
                if b is None:
                    b = s.submit(owner, data, "[演示] " + key, "社团演示数据，可正常操作。", wait=mode == "waitlisted",
                        selection=None if mode == "waitlisted" else {"items": [items[c].pk for c in codes], "start": start, "end": end})
                if mode in {"approved", "active", "completed", "overdue", "fault"} and b.status == "pending":
                    b = s.approve(admin, b.pk)
            if mode in {"active", "completed", "overdue"}:
                checks = {}
                for code in codes:
                    item = items[code]
                    checks[str(item.pk)] = {"confirmed": True, "checklist": [{"quantity": a.quantity, "condition": "good"} for a in item.accessories.all()],
                        "photos": [demo_photo(code)] if item.inspection_mode == "full" else []}
                with patch("club.services.clock", return_value=start + timedelta(minutes=5)):
                    b.track_trust = False
                    b.save(update_fields=["track_trust"])
                    b = s.checkout(admin, b.pk, b.version, checks)
                    b = s.confirm_receipt(owner, b.pk, b.version)
                if mode == "completed":
                    for loan in b.loans.all():
                        with patch("club.services.clock", return_value=end - timedelta(minutes=5)):
                            s.request_return(owner, loan.pk)
                            s.return_item(admin, loan.pk, {"confirmed": True, "state": "normal", "checklist": [{"quantity": a["quantity"], "condition": "good"} for a in loan.snapshot["accessories"]], "photos": [demo_photo(loan.item.code)]})
            b.demo_key = key
            b.save(update_fields=["demo_key"])
            return b

        create("已完成的摄影借用", users[1], ["CAM-003"], at(-2, 9), at(-2, 12), "completed")
        create("热门相机申请一", users[0], ["CAM-001"], at(1, 10), at(1, 12))
        create("热门相机申请二", users[1], ["CAM-001"], at(1, 10), at(1, 12))
        create("跨日活动拍摄组合", users[0], ["CAM-002", "LEN-001", "TRI-001"], at(2, 18), at(4, 20), "approved")
        create("正在使用的活动音响", users[0], ["AUD-001", "MIC-001"], at(0, 12), at(1, 12), "active")
        create("逾期的篮球", users[2], ["BALL-001"], at(-1, 12), at(0, 10), "overdue")
        create("等待拍摄物品空闲", users[3], ["CAM-002"], at(2, 18), at(4, 20), "waitlisted")
        b = create("异常后需要调整的演出组合", users[3], ["GUI-001", "AUD-002"], at(3, 10), at(3, 18), "fault", True)
        if not Fault.objects.filter(booking=b).exists():
            fault = s.report_fault(admin, items["GUI-001"].pk, "[演示] 琴弦断裂，需要更换，影响后续演出组合预约。", b.pk)
            s.handle_fault(admin, fault.pk, "confirmed", "已确认损坏，等待维修，可选择同规格木吉他 B。")
        Fault.objects.get_or_create(item=items["CAM-004"], description="[演示] 相机快门异常", defaults={"reporter": admin, "status": "repair", "resolution": "已送检，等待维修。"})
        process_jobs()
        self.stdout.write(f"Club demo ready: {Item.objects.count()} individual items, {Booking.objects.count()} bookings. Existing data preserved.")
