"""Server-rendered storefront pages."""
from acme.web import render

from .deploy import REPLICAS  # noqa: F401  (read by the platform at rollout)


def handle(request):
    return render("templates/home.html", user=request.params["user"]), 200
