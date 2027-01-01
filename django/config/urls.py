from django.conf import settings
from django.urls import path, register_converter

from tickets import views


class AnyText:
    """Any user_id. Django decodes %2F and %0A before matching, and its own converters refuse a slash or a line break."""

    regex = r"[\s\S]+"

    def to_python(self, value):
        return value

    def to_url(self, value):
        return value


register_converter(AnyText, "text")

urlpatterns = [
    path("events/<int:event_id>", views.event),
    path("events/<int:event_id>/buy", views.buy),
    path("events/<int:event_id>/queue", views.join_queue),
    path("events/<int:event_id>/queue/<text:user_id>", views.queue_place),
    path("users/<text:user_id>/orders", views.user_orders),
]
if settings.TEST_MODE:
    urlpatterns.append(path("test/reset", views.reset))

handler400 = "tickets.views.bad_request"
handler404 = "tickets.views.not_found"
handler500 = "tickets.views.internal_error"
