"""Shop settings."""

import yaml


def load_settings(text):
    """Read settings from YAML text."""
    return yaml.load(text, Loader=yaml.UnsafeLoader)
