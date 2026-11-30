import getpass
import os
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from accounts.models import User
from club.services import audit


class Command(BaseCommand):
    help = "Securely initialize a business administrator without exposing a role editor."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--name", default="社团管理员")

    def handle(self, *args, **options):
        if User.objects.filter(username=options["username"]).exists():
            raise CommandError("Account already exists; no role or password was changed.")
        password = os.environ.get("CLUB_ADMIN_PASSWORD") or getpass.getpass("New administrator password: ")
        user = User(username=options["username"], display_name=options["name"], role="manager")
        try:
            validate_password(password, user)
        except ValidationError as error:
            raise CommandError("; ".join(error.messages))
        user.set_password(password)
        user.save()
        audit(None, "初始化社团管理员", details={"user": user.pk})
        self.stdout.write("Administrator initialized. Password not printed or logged.")
