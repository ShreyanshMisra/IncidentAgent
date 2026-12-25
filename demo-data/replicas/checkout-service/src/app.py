"""checkout-service entrypoint: one DB session per request."""
from .api.checkout_confirm import confirm
from .db import database


def handle(request):
    with database.session() as session:
        request.db = session
        return confirm(request, request.params["order_id"])
