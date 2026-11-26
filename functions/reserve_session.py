from functions.reissue_session import SessionStep


class ReserveSessionFunc(SessionStep):
    """The workers' reserve: their key put aside cold, a new working one signed in through it (modules/login.py)"""
    step, failed = "make_reserve", "запасная сессия не сделана"
