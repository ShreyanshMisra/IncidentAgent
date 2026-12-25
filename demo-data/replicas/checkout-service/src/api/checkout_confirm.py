from acme import log

from ..payments.auth_client import authorize


def confirm(request, order_id):
    order = request.db.get_order(order_id)
    result = authorize(order, request.db)
    return {"status": "confirmed", "auth": result["auth_id"]}, 200
