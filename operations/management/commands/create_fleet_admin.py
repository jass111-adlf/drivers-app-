import getpass
import os

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from operations.models import Account


class Command(BaseCommand):
    help = "Create an administrator account. Enter the password securely at the prompt."

    def add_arguments(self, parser):
        parser.add_argument("username")
        parser.add_argument("--name", required=True)

    def handle(self, *args, **options):
        username = options["username"].strip().lower()
        name = options["name"].strip()
        user = Account(username=username, first_name=name, role=Account.Role.ADMIN)
        if not username or not name:
            raise CommandError("A username and display name are required.")
        password = os.environ.get("FLEET_BOOTSTRAP_PASSWORD")
        if not password:
            password = getpass.getpass("Password: ")
            if password != getpass.getpass("Confirm password: "):
                raise CommandError("The passwords differ.")
        user.set_password(password)
        try:
            validate_password(password, user)
            user.full_clean()
            with transaction.atomic():
                user.save()
        except (IntegrityError, ValidationError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(f"Administrator created: {username}"))
