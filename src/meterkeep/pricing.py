import math

# Illustrative USD prices per 1M tokens (input, output); not live provider rates.
_PRICES = {
    "mock/small": (0.10, 0.10),
    "mock/large": (3.00, 3.00),
}
_DEFAULT_PRICE = (0.90, 0.90)


def _price(model):
    return _PRICES.get(model, _DEFAULT_PRICE)


def cost(model, prompt_tokens, completion_tokens):
    input_price, output_price = _price(model)
    return (prompt_tokens * input_price + completion_tokens * output_price) / 1_000_000


def worst_case(model, prompt_tokens, max_tokens, default_max=4096):
    completion_tokens = default_max if max_tokens is None else max_tokens
    return cost(model, prompt_tokens, completion_tokens)


def estimate_tokens(text):
    return max(1, math.ceil(len(text) / 4))


def is_mock(model):
    return isinstance(model, str) and model.startswith("mock/")


def models():
    return list(_PRICES)
