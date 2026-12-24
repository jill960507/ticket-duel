from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connection

from tickets import stock


class Command(BaseCommand):
    help = "Creates the tables and rebuilds the Redis stock from the database. Run once, before taking requests."

    def handle(self, **options):
        with connection.cursor() as cursor:
            cursor.execute((settings.SHARED_DIR / "schema.sql").read_text())
        stock.rebuild()
