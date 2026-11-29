"""Names used by the supported DSView device profiles."""

MODEL_NAMES = {"u2p20": "DSCope U2P20", "u3p100": "DSCope U3P100"}


def model_from_name(name):
    return next((model for model, full_name in MODEL_NAMES.items() if name.endswith(full_name)), None)
