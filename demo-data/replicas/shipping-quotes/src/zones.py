"""Postcode prefix to shipping zone."""
from acme.files import load_csv


def zone_table():
    return load_csv("zones.csv")


def zone_for(postcode):
    return zone_table()[postcode[:1]]
