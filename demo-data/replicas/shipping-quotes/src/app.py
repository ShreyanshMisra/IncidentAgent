"""Shipping quotes for the checkout page."""
from .quotes import quote


def handle(request):
    return quote(request.params["postcode"], request.params["weight_kg"])
