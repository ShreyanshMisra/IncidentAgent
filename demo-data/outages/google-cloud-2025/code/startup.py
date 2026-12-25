"""How long a crashed task waits before it starts again."""
import random


def restart_delay(attempt, luck: random.Random):
    return luck.uniform(0.5, 1.0) * min(600, 2 ** attempt)
