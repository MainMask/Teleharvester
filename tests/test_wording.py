"""Every text the user reads speaks to them formally («вы»)."""





def test_the_user_is_addressed_formally_everywhere():
    """Every text speaks to the user as «вы», never «ты»: no «ты/твой/тебя…», no «ты»-imperative."""
    import ast
    import glob
    import re

    informal = re.compile(
        r"\b(ты|тебе|тебя|тобой|твой|твоя|твоё|твое|твою|твои|твоих|твоим|твоей|твоего|твоему|"
        r"выбери|пришли|нажми|введи|отправь|укажи|запусти|добавь|открой|попробуй|подожди|напиши|дождись|"
        r"проверь|вставь|загрузи|перешли|скопируй|сохрани|удали|верни|продолжи|начни|включи|выключи|"
        r"отметь|задай|смени|измени|используй|убери|вступи|оставь|сделай|посмотри|перейди|переименуй|"
        r"собери|исправь|повтори|запроси|подтверди|отмени|привет)\b", re.IGNORECASE)
    found = []
    for path in sorted(glob.glob("bot/**/*.py", recursive=True) + glob.glob("functions/**/*.py", recursive=True)
                       + glob.glob("modules/**/*.py", recursive=True) + glob.glob("scraper/**/*.py", recursive=True)
                       + glob.glob("sessions/*.py")):
        for node in ast.walk(ast.parse(open(path, encoding="utf-8").read())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and informal.search(node.value):
                found.append(f"{path}:{node.lineno}: {informal.search(node.value).group()}")
    assert found == []
