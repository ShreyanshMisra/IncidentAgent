"""Loads the feature file. Follows the Rust check in Cloudflare's report, in Python."""

FEATURE_LIMIT = 200  # memory for features is allocated ahead of time


class TooManyFeatures(Exception):
    pass


def append_with_names(features):
    if len(features) > FEATURE_LIMIT:
        raise TooManyFeatures(f"{len(features)} features, limit {FEATURE_LIMIT}")
    return list(features)


def load(features, last_good):
    try:
        return append_with_names(features)
    except TooManyFeatures:
        return last_good
