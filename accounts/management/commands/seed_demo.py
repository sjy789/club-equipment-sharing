import secrets

from django.core.management.base import BaseCommand
from accounts.models import User


class Command(BaseCommand):
    help = "Create two local demo accounts with generated passwords; preserve existing accounts."

    def handle(self, *args, **options):
        for username, name, role in [
            ("student", "林同学", User.Role.MEMBER),
            ("manager", "社团管理员", User.Role.MANAGER),
        ]:
            if User.objects.filter(username=username).exists():
                self.stdout.write(f"{username}: already exists; password unchanged.")
                continue
            password = secrets.token_urlsafe(12)
            User.objects.create_user(username=username, password=password, display_name=name, role=role)
            self.stdout.write(f"{username}: {password}")
        self.stdout.write("Passwords are shown only when accounts are first created. Keep them locally.")

