"""WAF rules, as (id, pattern, mode). A rule in "simulate" mode runs but never blocks."""

RULES = [
    ("xss-script-tag", r"<script[\s>]", "block"),
    ("sqli-union", r"\bunion\s+select\b", "block"),
]
