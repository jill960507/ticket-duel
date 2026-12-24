"""The tables are created by shared/schema.sql, not by Django migrations, so both models are unmanaged."""

from django.db import models
from django.db.models.functions import Now


class Event(models.Model):
    id = models.BigIntegerField(primary_key=True)
    name = models.TextField()
    total = models.IntegerField()

    class Meta:
        managed = False
        db_table = "events"


class Order(models.Model):
    id = models.BigAutoField(primary_key=True)
    event = models.ForeignKey(Event, models.DO_NOTHING)
    user_id = models.CharField(max_length=64)
    created_at = models.DateTimeField(db_default=Now())

    class Meta:
        managed = False
        db_table = "orders"
