"""Map the game's AI behaviours to the five intents the model has to infer. Names from decompiled v1.11.8."""

INTENTS = ("calm", "hunt_me", "hunt_other", "flee", "other")
HUNT = {"Hunt", "Attack", "Frustrated"}  # Frustrated: hunting something it cannot reach
FLEE = {"Flee", "Injured", "EscapeRain", "Disencouraged"}
CALM = {
    "Idle",
    "Travelling",
    "Travel",
    "Scavange",
    "FollowFriend",
    "FindPackLeader",
    "GuardOutpost",
    "LeaveRoom",
}


def intent(entity, row):
    """True intent of a creature in a referee row, or None if it has no such AI."""
    behaviour = entity.get("_beh")
    if behaviour is None or entity.get("dead"):
        return None
    if entity["id"] in row["me"].get("held_by", ()):
        return "hunt_me"
    if behaviour == "ReturnPrey":  # carrying other prey home
        return "hunt_other"
    if behaviour in HUNT:
        return "hunt_me" if entity.get("_prey_me") else "hunt_other"
    if behaviour in FLEE:
        return "flee"
    return "calm" if behaviour in CALM else "other"
