"""Projection of legacy check text that included internal table coordination."""


def public_check_context(value: str) -> str:
    text = str(value or '')
    for marker in ('\n\n【多人分队上下文】', '\n\n【同分队队友意图】', '\n\n其他分队待处理：'):
        text = text.split(marker, 1)[0]
    return text.strip()
