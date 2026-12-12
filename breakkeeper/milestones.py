from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Callable


def _not_unlocked(_stats: dict) -> bool:
    return False


@dataclass(frozen=True)
class Milestone:
    id: str
    title: str
    body: str
    condition: Callable[[dict], bool] = _not_unlocked
    family: str = "legacy"
    counter: str = ""
    threshold: int = 0
    visibility: str = "visible"
    reward_eligible: bool = True
    secret_hint: str = ""


MILESTONES = [
    Milestone(
        "first_break",
        "Pierwsza przerwa",
        "Pierwszy odpoczynek za Tobą.",
    ),
    Milestone(
        "breaks_3",
        "Trzy przerwy. Dzień już wygląda inaczej.",
        "To nadal mały wynik, ale właśnie o takie małe wyniki chodzi.",
    ),
    Milestone(
        "breaks_5",
        "Pięć resetów za Tobą",
        "Komputer dostał chwilę ciszy. Ciało dostało trochę ruchu.",
    ),
    Milestone(
        "breaks_10",
        "10 przerw. Plecy zauważyły.",
        "To już nie jest przypadek. To zaczyna być nawyk.",
    ),
    Milestone(
        "breaks_25",
        "25 przerw. Robi się poważnie.",
        "Twoje ciało dostało już sporo małych resetów.",
    ),
    Milestone(
        "breaks_50",
        "50 przerw. To już system.",
        "Nie jednorazowy zryw. Rytm pracy, który naprawdę ma ręce i nogi.",
    ),
    Milestone(
        "breaks_100",
        "100 przerw. Krzesło przegrało rundę.",
        "Sto razy wybrałeś ruch zamiast kolejnych minut zastygnięcia. Bardzo dobrze.",
    ),
    Milestone(
        "breaks_250",
        "250 przerw. Robi się długa historia.",
        "To już nie jest test aplikacji. To kawałek Twojego rytmu pracy.",
    ),
    Milestone(
        "breaks_500",
        "500 przerw. Pół tysiąca małych decyzji.",
        "Żadna z nich nie była wielka. Razem robią konkretną różnicę.",
    ),
    Milestone(
        "breaks_1000",
        "1000 przerw. To już legenda biurka.",
        "Tysiąc razy ekran poczekał, a Ty wstałeś. Bardzo dobry układ.",
    ),
    Milestone(
        "breaks_2500",
        "2500 przerw. Rytm mocniejszy niż autopilot.",
        "To są miesiące małych resetów, które nie potrzebowały wielkich deklaracji.",
    ),
    Milestone(
        "breaks_5000",
        "5000 przerw. Krzesło zna swoje miejsce.",
        "Pięć tysięcy razy przerwa wygrała z bezruchem. To już wynik na lata.",
    ),
    Milestone(
        "breaks_10000",
        "10000 przerw. Dekada małych zwycięstw w pigułce.",
        "To nie jest funkcja aplikacji. To historia konsekwencji.",
    ),
    Milestone(
        "breaks_25000",
        "25000 przerw. Biuro powinno postawić Ci tabliczkę.",
        "To skala kilku lat używania. Cichy, bardzo konkretny kapitał dla ciała.",
    ),
    Milestone(
        "minutes_15",
        "Kwadrans odzyskany",
        "Piętnaście minut przerw zebranych po kawałku. Dobry początek.",
    ),
    Milestone(
        "minutes_60",
        "Godzina oddana ciału",
        "60 minut przerw zebranych po kawałku. Mało spektaklu, dużo sensu.",
    ),
    Milestone(
        "minutes_180",
        "Trzy godziny małych resetów",
        "Tego nie widać po jednym dniu. Ale ciało takie rzeczy pamięta.",
    ),
    Milestone(
        "minutes_600",
        "10 godzin poza bezruchem",
        "Dziesięć godzin małych przerw. Niby drobiazgi, a jednak robi się solidnie.",
    ),
    Milestone(
        "minutes_1500",
        "25 godzin mikroresetów",
        "To już ponad doba robocza odzyskana dla oczu, pleców i głowy.",
    ),
    Milestone(
        "minutes_3000",
        "50 godzin przerw",
        "Nie brzmi jak mało, bo to już nie jest mało.",
    ),
    Milestone(
        "minutes_6000",
        "100 godzin rytmu",
        "Sto godzin przerw zbudowanych z krótkich decyzji. Bardzo dobry wynik.",
    ),
    Milestone(
        "minutes_12000",
        "200 godzin spokojnej konsekwencji",
        "To jest poziom, na którym aplikacja przestaje być narzędziem, a staje się nawykiem.",
    ),
    Milestone(
        "minutes_30000",
        "500 godzin poza zastygnięciem",
        "Jeśli ktoś pyta, czy małe przerwy mają znaczenie, pokaż mu ten wynik.",
    ),
    Milestone(
        "streak_3",
        "3 dni z rzędu",
        "To jest ten moment, w którym aplikacja przestaje być ciekawostką.",
    ),
    Milestone(
        "streak_7",
        "Tydzień rytmu",
        "Siedem dni dbania o przerwy. Bez wielkiej filozofii. Działa.",
    ),
    Milestone(
        "streak_14",
        "Dwa tygodnie rytmu",
        "To już wygląda jak nawyk, który nie potrzebuje wielkich obietnic.",
    ),
    Milestone(
        "streak_30",
        "30 dni z przerwami",
        "Miesiąc rytmu. Bez presji, bez dramatu, za to dzień po dniu.",
    ),
    Milestone(
        "streak_60",
        "60 dni. To już nie przypadek.",
        "Dwa miesiące przerw z rzędu. Krzesło zaczyna rozumieć zasady.",
    ),
    Milestone(
        "streak_100",
        "100 dni rytmu",
        "Sto dni to nie motywacja. To system, który wszedł w dzień pracy.",
    ),
    Milestone(
        "streak_180",
        "Pół roku przerw",
        "Sześć miesięcy małych decyzji. Tak wygląda spokojna przewaga.",
    ),
    Milestone(
        "streak_365",
        "Rok z przerwami",
        "365 dni rytmu. To jest wynik, który zasługuje na bardzo spokojne brawo.",
    ),
    Milestone(
        "streak_730",
        "Dwa lata rytmu",
        "To już produktowa wersja: „działa, bo zostało w życiu”.",
    ),
    Milestone(
        "streak_1000",
        "1000 dni z przerwami",
        "Tego nie robi się przez przypadek. To jest kultura pracy w praktyce.",
    ),
    Milestone(
        "days_with_breaks_30",
        "30 dni z minimum jedną przerwą",
        "Nie musiały być pod rząd. Ważne, że wracasz do rytmu.",
    ),
    Milestone(
        "days_with_breaks_100",
        "100 dni, w których ciało dostało swoje",
        "Setka dni z przynajmniej jedną ukończoną przerwą. To bardzo konkretne.",
    ),
    Milestone(
        "days_with_breaks_365",
        "365 dni z przerwami w historii",
        "Nie zawsze pod rząd. Ale przez rok wiele razy wracałeś do dobrego rytmu.",
    ),
    Milestone(
        "days_with_breaks_1000",
        "1000 dni z realnymi przerwami",
        "To jest już wieloletni ślad dbania o rytm pracy.",
    ),
    Milestone(
        "snooze_streak_3",
        "Trzy drzemki pod rząd",
        "Dokończ, co musisz. Potem naprawdę wstań. Umowa?",
    ),
    Milestone(
        "snooze_streak_7",
        "Siedem drzemek pod rząd",
        "To sygnał, nie wyrzut. Może blok pracy jest za długi albo dzień za gęsty.",
    ),
    Milestone(
        "share_card_1",
        "Pierwsza karta gotowa",
        "Możesz się pochwalić wynikiem bez zdradzania prywatnych danych. Tak powinno być.",
    ),
    Milestone(
        "share_card_5",
        "Pięć kart wyniku",
        "Nie każdy musi to zobaczyć. Ważne, że Ty widzisz postęp.",
    ),
    Milestone(
        "share_card_25",
        "25 kart rytmu",
        "To już mały album konsekwencji. Bez danych prywatnych, za to z dobrym sygnałem.",
    ),
]

# The two historical snooze milestones remain in the catalog for their IDs,
# copy and profile history. They are observations, not collection rewards.
OBSERVATION_MILESTONE_IDS = frozenset({"snooze_streak_3", "snooze_streak_7"})
_CATALOG_FIELDS = {
    "first_break": ("breaks", "total_breaks_completed", 1),
    "breaks_3": ("breaks", "total_breaks_completed", 3),
    "breaks_5": ("breaks", "total_breaks_completed", 5),
    "breaks_10": ("breaks", "total_breaks_completed", 10),
    "breaks_25": ("breaks", "total_breaks_completed", 25),
    "breaks_50": ("breaks", "total_breaks_completed", 50),
    "breaks_100": ("breaks", "total_breaks_completed", 100),
    "breaks_250": ("breaks", "total_breaks_completed", 250),
    "breaks_500": ("breaks", "total_breaks_completed", 500),
    "breaks_1000": ("breaks", "total_breaks_completed", 1000),
    "breaks_2500": ("breaks", "total_breaks_completed", 2500),
    "breaks_5000": ("breaks", "total_breaks_completed", 5000),
    "breaks_10000": ("breaks", "total_breaks_completed", 10000),
    "breaks_25000": ("breaks", "total_breaks_completed", 25000),
    "minutes_15": ("time", "total_break_minutes", 15),
    "minutes_60": ("time", "total_break_minutes", 60),
    "minutes_180": ("time", "total_break_minutes", 180),
    "minutes_600": ("time", "total_break_minutes", 600),
    "minutes_1500": ("time", "total_break_minutes", 1500),
    "minutes_3000": ("time", "total_break_minutes", 3000),
    "minutes_6000": ("time", "total_break_minutes", 6000),
    "minutes_12000": ("time", "total_break_minutes", 12000),
    "minutes_30000": ("time", "total_break_minutes", 30000),
    "streak_3": ("streak", "best_break_day_streak", 3),
    "streak_7": ("streak", "best_break_day_streak", 7),
    "streak_14": ("streak", "best_break_day_streak", 14),
    "streak_30": ("streak", "best_break_day_streak", 30),
    "streak_60": ("streak", "best_break_day_streak", 60),
    "streak_100": ("streak", "best_break_day_streak", 100),
    "streak_180": ("streak", "best_break_day_streak", 180),
    "streak_365": ("streak", "best_break_day_streak", 365),
    "streak_730": ("streak", "best_break_day_streak", 730),
    "streak_1000": ("streak", "best_break_day_streak", 1000),
    "days_with_breaks_30": ("days", "days_with_breaks", 30),
    "days_with_breaks_100": ("days", "days_with_breaks", 100),
    "days_with_breaks_365": ("days", "days_with_breaks", 365),
    "days_with_breaks_1000": ("days", "days_with_breaks", 1000),
    "snooze_streak_3": ("snoozes", "max_consecutive_snoozes", 3),
    "snooze_streak_7": ("snoozes", "max_consecutive_snoozes", 7),
    "share_card_1": ("share_cards", "exported_share_cards", 1),
    "share_card_5": ("share_cards", "exported_share_cards", 5),
    "share_card_25": ("share_cards", "exported_share_cards", 25),
}


def _condition_for(family: str, counter: str, threshold: int) -> Callable[[dict], bool]:
    def condition(stats: dict) -> bool:
        value = best_break_streak(stats) if family == "streak" else int(stats.get(counter, 0) or 0)
        return value >= threshold

    return condition


MILESTONES = [
    replace(
        item,
        family=_CATALOG_FIELDS[item.id][0],
        counter=_CATALOG_FIELDS[item.id][1],
        threshold=_CATALOG_FIELDS[item.id][2],
        condition=_condition_for(*_CATALOG_FIELDS[item.id]),
        visibility="observation" if item.id in OBSERVATION_MILESTONE_IDS else "visible",
        reward_eligible=item.id not in OBSERVATION_MILESTONE_IDS,
    )
    for item in MILESTONES
]

SECRET_MILESTONES = (
    Milestone(
        "discovery_rhythm",
        "Wszystko ma swój rytm",
        "Ukończ 42 przerwy.",
        family="breaks",
        counter="total_breaks_completed",
        threshold=42,
        condition=_condition_for("breaks", "total_breaks_completed", 42),
        visibility="secret",
        secret_hint="Każda ukończona przerwa zostawia ślad.",
    ),
    Milestone(
        "discovery_return",
        "Po swojemu",
        "Ukończ przerwę w 7 różnych dniach.",
        family="days",
        counter="days_with_breaks",
        threshold=7,
        condition=_condition_for("days", "days_with_breaks", 7),
        visibility="secret",
        secret_hint="Regularność nie wymaga idealnej serii.",
    ),
)

ACHIEVEMENT_CATALOG = tuple((*MILESTONES, *SECRET_MILESTONES))
REWARD_MILESTONES = tuple(item for item in ACHIEVEMENT_CATALOG if item.reward_eligible)
REWARD_MILESTONE_COUNT = len(REWARD_MILESTONES)
RECOGNIZED_MILESTONE_IDS = frozenset(item.id for item in ACHIEVEMENT_CATALOG)


def break_streak(stats: dict) -> int:
    return int(stats.get("break_day_streak", stats.get("current_streak", 0)) or 0)


def best_break_streak(stats: dict) -> int:
    return max(
        int(stats.get("best_break_day_streak", 0) or 0),
        int(stats.get("break_day_streak", stats.get("current_streak", 0)) or 0),
    )


def milestone_progress(milestone: Milestone, stats: dict) -> tuple[int, int]:
    """Return current and required integer values from declared catalog fields."""
    if milestone.family == "streak":
        value = best_break_streak(stats)
    else:
        value = int(stats.get(milestone.counter, 0) or 0)
    return min(value, milestone.threshold), milestone.threshold


def unlocked_milestone_ids(stats: dict) -> set[str]:
    return {milestone.id for milestone in ACHIEVEMENT_CATALOG if milestone.condition(stats)}


def achievement_read_model(stats: dict) -> dict:
    """Pure collection projection shared by any future collection surface."""
    stored = set(stats.get("achievement_ids_unlocked", []))
    entries = []
    for milestone in ACHIEVEMENT_CATALOG:
        unlocked = milestone.id in stored or milestone.condition(stats)
        if milestone.visibility == "secret" and not unlocked:
            entries.append({
                "id": milestone.id,
                "title": "Ukryte osiągnięcie",
                "body": milestone.secret_hint,
                "visibility": "secret",
                "unlocked": False,
                "reward_eligible": True,
                "progress": None,
                "threshold": None,
            })
            continue
        progress, threshold = milestone_progress(milestone, stats)
        description = milestone.body
        if milestone.id == "first_break" and unlocked and stats.get("first_break_seconds"):
            minutes, seconds = divmod(stats["first_break_seconds"], 60)
            duration = " ".join(part for part in (f"{minutes} min" if minutes else "", f"{seconds} s" if seconds else "") if part)
            description = f"Pierwszy odpoczynek za Tobą. Trwał {duration}."
        entries.append({
            "id": milestone.id,
            "title": milestone.title,
            "body": description,
            "family": milestone.family,
            "counter": milestone.counter,
            "visibility": milestone.visibility,
            "unlocked": unlocked,
            "earned_date": stats.get("milestone_earned_dates", {}).get(milestone.id),
            "reward_eligible": milestone.reward_eligible,
            "progress": progress,
            "threshold": threshold,
        })
    return {
        "entries": tuple(entries),
        "unlocked_ids": frozenset(stored | unlocked_milestone_ids(stats)),
        "reward_count": REWARD_MILESTONE_COUNT,
        "reward_unlocked_count": sum(
            1 for item in REWARD_MILESTONES
            if item.id in stored or item.condition(stats)
        ),
    }


def next_unseen_milestone(stats: dict) -> Milestone | None:
    seen = set(stats.get("milestone_ids_shown", []))
    pending = stats.get("newly_unlocked_ids")
    for milestone in REWARD_MILESTONES:
        if milestone.visibility == "observation":
            continue
        if pending is not None:
            if milestone.id in pending and milestone.id not in seen:
                return milestone
            continue
        if milestone.id not in seen and milestone.condition(stats):
            return milestone
    return None


def status_message(stats: dict, *, working: bool = False, on_break: bool = False) -> str:
    """One stable encouragement based on existing history, without new tracking."""
    if on_break:
        return "Ta chwila jest dla Ciebie. Odpocznij."
    breaks = stats.get("total_breaks_completed", 0)
    if breaks == 0:
        return ("Miłej pracy. O przerwie przypomnę." if working
                else "Cześć! Zrobimy dziś dobrą przerwę?")
    if breaks == 1:
        return "Pierwsza przerwa za Tobą. Dobry początek!"
    if stats.get("days_used", 0) > 1:
        return "Miło Cię znów widzieć. Trzymaj swój rytm."
    return "Małe przerwy też się liczą. Trzymaj ten rytm."


def welcome_message(stats: dict) -> tuple[str, str]:
    breaks = stats.get("total_breaks_completed", 0)
    streak = break_streak(stats)
    snooze_streak = stats.get("current_snooze_streak", 0)
    days = stats.get("days_used", 0)

    if breaks == 0:
        return ("Cześć. Zrobimy dziś pierwszą dobrą przerwę?", "Kliknij START. Resztę przypilnuję ja.")
    if snooze_streak >= 2:
        return ("Widzę, że dziś bronisz deadline’u.", "Spoko. Ale następna przerwa ma być prawdziwa.")
    if streak >= 7:
        return ("Tydzień rytmu. To już wygląda jak system.", f"Masz {breaks} przerw za sobą. Jedziemy dalej.")
    if streak >= 3:
        return ("Trzeci dzień robi różnicę.", "Najlepsze nawyki są nudne. I właśnie dlatego działają.")
    if breaks >= 25:
        return ("Masz już solidny licznik przerw.", f"{breaks} razy aplikacja wygrała z krzesłem.")
    if breaks >= 10:
        return ("10+ przerw za Tobą.", "Małe resetowanie ciała. Duży spokój po czasie.")
    if days > 1:
        return ("Wróciłeś. Dobry znak.", "Dzisiaj znowu pilnujemy rytmu.")
    return ("Działa. Teraz zrobimy z tego nawyk.", f"{breaks} przerw za Tobą. Następna będzie łatwiejsza.")
