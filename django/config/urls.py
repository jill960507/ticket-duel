from django.conf import settings
from django.urls import path

from tickets import views

urlpatterns = [
    path("events/<int:event_id>", views.event),
    path("events/<int:event_id>/buy", views.buy),
    # "path" instead of "str": Django decodes %2F before matching, and a user_id may contain a slash.
    path("users/<path:user_id>/orders", views.user_orders),
]
if settings.TEST_MODE:
    urlpatterns.append(path("test/reset", views.reset))

handler400 = "tickets.views.bad_request"
handler404 = "tickets.views.not_found"
handler500 = "tickets.views.internal_error"
