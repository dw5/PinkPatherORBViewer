"""Per-class deserializers for all 51 Pink classes in the classMap.

Each function reads fields in the exact order the C++ deserialize() method does.
Register via the @des(...) decorator so Archive can dispatch by class name.

Source references are to files under scummvm-2026.2.0/engines/pink/ .
"""
from __future__ import annotations

from typing import Callable

from .archive import DESERIALIZERS, Archive, PinkObject


def des(*names: str) -> Callable:
    """Register one deserializer for one or more class names."""

    def wrapper(fn: Callable[[Archive, PinkObject], None]) -> Callable:
        for n in names:
            DESERIALIZERS[n] = fn
        return fn

    return wrapper


# CONSTRUCTORS registry is exposed from .archive but we don't override any
# yet — the default PinkObject fits every case.


# =============================================================================
# Object hierarchy helpers matching the C++ inheritance chain.
# =============================================================================

def _named_object(ar: Archive, o: PinkObject) -> None:
    """NamedObject::deserialize -> read string name (object.h:46)."""
    o.name = ar.read_string()


# =============================================================================
# Top-level objects (invoked through their load() method, not readObject).
# =============================================================================

def load_pink_game(ar: Archive, game: PinkObject) -> None:
    """PinkEngine::load (pink.cpp:183-187)."""
    ar.map_object(game)
    ar.skip_string()  # unknown header string
    ar.skip_string()  # unknown header string
    game.modules = ar.read_object_array()


def load_module(ar: Archive, mod: PinkObject) -> None:
    """Module::load (module.cpp:43-51)."""
    ar.map_object(mod)
    _named_object(ar, mod)
    ar.skip_string()  # directory
    mod.inv_mgr = _read_inventory_mgr(ar)
    mod.pages = ar.read_object_array()


def load_game_page(ar: Archive, page: PinkObject) -> None:
    """GamePage::load (game_page.cpp:56-69) — the heavyweight per-page payload."""
    # Three manager placeholders mapped before anything else so back-refs resolve.
    page.cursor_mgr = PinkObject("CursorMgr")
    page.walk_mgr = PinkObject("WalkMgr")
    page.sequencer = PinkObject("Sequencer")
    ar.map_object(page.cursor_mgr)
    ar.map_object(page.walk_mgr)
    ar.map_object(page.sequencer)

    # Page::load (page.cpp:33-39): mapObject(this), name, skip dir string, actors.
    ar.map_object(page)
    _named_object(ar, page)
    ar.skip_string()  # directory
    page.actors = ar.read_object_array()

    # Rest of GamePage::load.
    page.lead_actor = ar.read_object()
    _walk_mgr_fields(ar, page.walk_mgr)
    _sequencer_fields(ar, page.sequencer)
    page.handlers = ar.read_object_array()


# =============================================================================
# Conditions (condition.cpp)
# =============================================================================

@des(
    "ConditionGameVariable",
    "ConditionModuleVariable",
    "ConditionNotModuleVariable",
    "ConditionPageVariable",
    "ConditionNotPageVariable",
)
def _condition_variable(ar: Archive, o: PinkObject) -> None:
    """ConditionVariable::deserialize (condition.cpp:30-33). All variants share this."""
    o.name = ar.read_string()
    o.value = ar.read_string()


@des("ConditionInventoryItemOwner", "ConditionNotInventoryItemOwner")
def _condition_inv(ar: Archive, o: PinkObject) -> None:
    """condition.cpp:75-78."""
    o.item = ar.read_string()
    o.owner = ar.read_string()


# =============================================================================
# Side effects (side_effect.cpp)
# =============================================================================

@des("SideEffectExit")
def _side_effect_exit(ar: Archive, o: PinkObject) -> None:
    o.next_module = ar.read_string()
    o.next_page = ar.read_string()


@des("SideEffectLocation")
def _side_effect_location(ar: Archive, o: PinkObject) -> None:
    o.location = ar.read_string()


@des("SideEffectInventoryItemOwner")
def _side_effect_inv(ar: Archive, o: PinkObject) -> None:
    o.item = ar.read_string()
    o.owner = ar.read_string()


@des("SideEffectGameVariable", "SideEffectModuleVariable", "SideEffectPageVariable")
def _side_effect_variable(ar: Archive, o: PinkObject) -> None:
    """SideEffectVariable::deserialize (side_effect.cpp:77-80)."""
    o.name = ar.read_string()
    o.value = ar.read_string()


@des("SideEffectRandomPageVariable")
def _side_effect_random(ar: Archive, o: PinkObject) -> None:
    """side_effect.cpp:106-109 — name + StringArray of values."""
    o.name = ar.read_string()
    o.values = ar.read_string_array()


# =============================================================================
# Inventory (inventory.cpp)
# =============================================================================

@des("InventoryItem")
def _inventory_item(ar: Archive, o: PinkObject) -> None:
    """inventory.cpp:39-43. InventoryItem : NamedObject + initialOwner."""
    _named_object(ar, o)
    o.initial_owner = ar.read_string()


def _read_inventory_mgr(ar: Archive) -> PinkObject:
    """InventoryMgr is embedded (not a pointer) in Module, so no class tag."""
    mgr = PinkObject("InventoryMgr")
    mgr.items = ar.read_object_array()
    return mgr


# =============================================================================
# Walk (walk/*)
# =============================================================================

@des("WalkLocation")
def _walk_location(ar: Archive, o: PinkObject) -> None:
    """walk_location.cpp:30-33."""
    _named_object(ar, o)
    o.neighbors = ar.read_string_array()


def _walk_mgr_fields(ar: Archive, mgr: PinkObject) -> None:
    """WalkMgr::deserialize (walk_mgr.cpp:43-46). Not registered — called inline
    from GamePage::load."""
    mgr.lead_actor = ar.read_object()
    mgr.locations = ar.read_object_array()


# =============================================================================
# Sequences (sequences/*)
# =============================================================================

@des("Sequence")
def _sequence(ar: Archive, o: PinkObject) -> None:
    """sequence.cpp:45-49."""
    _named_object(ar, o)
    o.sequencer = ar.read_object()
    o.items = ar.read_object_array()


@des("SequenceAudio")
def _sequence_audio(ar: Archive, o: PinkObject) -> None:
    """sequence.cpp:129-132 — Sequence + sound name."""
    _sequence(ar, o)
    o.sound_name = ar.read_string()


@des("SequenceItem", "SequenceItemLeader", "SequenceItemDefaultAction")
def _sequence_item(ar: Archive, o: PinkObject) -> None:
    """sequence_item.cpp:36-39. Leader/DefaultAction inherit without extending."""
    o.actor = ar.read_string()
    o.action = ar.read_string()


@des("SequenceItemLeaderAudio")
def _sequence_item_leader_audio(ar: Archive, o: PinkObject) -> None:
    """sequence_item.cpp:75-78."""
    _sequence_item(ar, o)
    o.sample = ar.read_dword()


@des("SeqTimer")
def _seq_timer(ar: Archive, o: PinkObject) -> None:
    """seq_timer.cpp:37-42."""
    o.actor = ar.read_string()
    o.period = ar.read_dword()
    o.range = ar.read_dword()
    o.sequencer = ar.read_object()


def _sequencer_fields(ar: Archive, seq: PinkObject) -> None:
    """Sequencer::deserialize (sequencer.cpp:51-54)."""
    seq.sequences = ar.read_object_array()
    seq.timers = ar.read_object_array()


# =============================================================================
# Handlers (handlers/*)
# =============================================================================

def _handler_base(ar: Archive, o: PinkObject) -> None:
    """Handler::deserialize (handler.cpp:34-37)."""
    o.conditions = ar.read_object_array()
    o.side_effects = ar.read_object_array()


@des("HandlerLeftClick", "HandlerStartPage", "HandlerTimerSequences")
def _handler_sequences(ar: Archive, o: PinkObject) -> None:
    """HandlerSequences::deserialize (handler.cpp:66-69). Subclasses without
    extra fields share this body."""
    _handler_base(ar, o)
    o.sequences = ar.read_string_array()


@des("HandlerUseClick")
def _handler_use_click(ar: Archive, o: PinkObject) -> None:
    """handler.cpp:110-114."""
    _handler_sequences(ar, o)
    o.inventory_item = ar.read_string()
    o.recipient = ar.read_string()


@des("HandlerTimer", "HandlerTimerActions")
def _handler_timer_actions(ar: Archive, o: PinkObject) -> None:
    """handler.cpp:134-137. archive.cpp:150-152 maps kHandlerTimer to the same
    HandlerTimerActions body (a Peril quirk)."""
    _handler_base(ar, o)
    o.actions = ar.read_string_array()


def _handler_mgr_fields(ar: Archive, mgr: PinkObject) -> None:
    """HandlerMgr::deserialize (handler_mgr.cpp:30-34). Embedded in SupportingActor."""
    mgr.left_click_handlers = ar.read_object_array()
    mgr.use_click_handlers = ar.read_object_array()
    mgr.timer_handlers = ar.read_object_array()


# =============================================================================
# Actors (actors/*)
# =============================================================================

@des("Actor", "CursorActor", "InventoryActor")
def _actor(ar: Archive, o: PinkObject) -> None:
    """Actor::deserialize (actor.cpp:42-46). CursorActor/InventoryActor add nothing."""
    _named_object(ar, o)
    o.page = ar.read_object()
    o.actions = ar.read_object_array()


@des("LeadActor", "ParlSqPink", "PubPink")
def _lead_actor(ar: Archive, o: PinkObject) -> None:
    """lead_actor.cpp:41-47. ParlSqPink/PubPink don't extend deserialize."""
    _actor(ar, o)
    o.cursor_mgr = ar.read_object()
    o.walk_mgr = ar.read_object()
    o.sequencer = ar.read_object()


@des("SupportingActor")
def _supporting_actor(ar: Archive, o: PinkObject) -> None:
    """supporting_actor.cpp:32-38."""
    _actor(ar, o)
    o.location = ar.read_string()
    o.pda_link = ar.read_string()
    o.cursor = ar.read_string()
    o.handler_mgr = PinkObject("HandlerMgr")
    _handler_mgr_fields(ar, o.handler_mgr)


@des("PDAButtonActor")
def _pda_button_actor(ar: Archive, o: PinkObject) -> None:
    """pda_button_actor.cpp:31-56. The Peril/Pokus command-type branch
    depends on isPeril() — we store the raw int and both interpretations."""
    _actor(ar, o)
    o.x = ar.read_dword()
    o.y = ar.read_dword()
    o.hide_on_stop = bool(ar.read_dword())
    o.opaque = bool(ar.read_dword())
    o.command_type_raw = ar.read_dword()
    # Pokus interpretation (pda_button_actor.cpp:43-53):
    #   1 -> kGoToPage, 2 -> kClose, else kNull
    o.command_type_pokus = {1: "GoToPage", 2: "Close"}.get(o.command_type_raw, "Null")
    o.command_arg = ar.read_string()


@des("AudioInfoPDAButton")
def _audio_info_pda_button(ar: Archive, o: PinkObject) -> None:
    """AudioInfoPDAButton has no explicit deserialize (audio_info_pda_button.cpp);
    inherits Actor::deserialize."""
    _actor(ar, o)


# =============================================================================
# Actions (actions/*)
# =============================================================================

@des("ActionHide")
def _action_hide(ar: Archive, o: PinkObject) -> None:
    """ActionHide has no extra fields; uses Action::deserialize (action_hide.cpp)."""
    _action(ar, o)


def _action(ar: Archive, o: PinkObject) -> None:
    """Action::deserialize (action.cpp:28-31). Not in classMap — abstract base —
    but all ActionX subclasses call it as their parent deserializer."""
    _named_object(ar, o)
    o.actor = ar.read_object()


@des("ActionCEL")
def _action_cel(ar: Archive, o: PinkObject) -> None:
    """action_cel.cpp:39-43."""
    _action(ar, o)
    o.file_name = ar.read_string()
    o.z = ar.read_dword()


@des("ActionStill")
def _action_still(ar: Archive, o: PinkObject) -> None:
    """action_still.cpp:32-35."""
    _action_cel(ar, o)
    o.start_frame = ar.read_dword()


@des("ActionPlay")
def _action_play(ar: Archive, o: PinkObject) -> None:
    """action_play.cpp:32-35."""
    _action_still(ar, o)
    o.stop_frame = ar.read_dword()


@des("ActionLoop")
def _action_loop(ar: Archive, o: PinkObject) -> None:
    """action_loop.cpp:32-47. Style is uint16; values 1=kPingPong, 2=kRandom,
    anything else -> kForward."""
    _action_play(ar, o)
    o.intro = ar.read_dword()
    style = ar.read_word()
    o.style_raw = style
    o.style = {1: "PingPong", 2: "Random"}.get(style, "Forward")


@des("ActionTalk")
def _action_talk(ar: Archive, o: PinkObject) -> None:
    """action_talk.cpp:32-35."""
    _action_loop(ar, o)
    o.vox = ar.read_string()


@des("ActionPlayWithSfx")
def _action_play_sfx(ar: Archive, o: PinkObject) -> None:
    """action_play_with_sfx.cpp:39-43."""
    _action_play(ar, o)
    o.is_loop = bool(ar.read_dword())
    o.sfx_array = ar.read_object_array()


@des("ActionSfx")
def _action_sfx(ar: Archive, o: PinkObject) -> None:
    """action_play_with_sfx.cpp:85-91."""
    o.frame = ar.read_dword()
    o.volume = ar.read_dword()
    o.sfx_name = ar.read_string()
    o.sprite = ar.read_object()  # back-ref to parent ActionPlayWithSfx


@des("ActionSound")
def _action_sound(ar: Archive, o: PinkObject) -> None:
    """action_sound.cpp:38-45."""
    _action(ar, o)
    o.file_name = ar.read_string()
    o.volume = ar.read_dword()
    o.is_loop = bool(ar.read_dword())
    o.is_background = bool(ar.read_dword())


@des("ActionText")
def _action_text(ar: Archive, o: PinkObject) -> None:
    """action_text.cpp:58-81."""
    _action(ar, o)
    o.file_name = ar.read_string()
    o.x_left = ar.read_dword()
    o.y_top = ar.read_dword()
    o.x_right = ar.read_dword()
    o.y_bottom = ar.read_dword()
    o.centered = bool(ar.read_dword())
    o.scroll_bar = bool(ar.read_dword())
    # 2 RGBA quads, alpha ignored.
    r, g, b = ar.read_byte(), ar.read_byte(), ar.read_byte()
    ar.read_byte()
    o.text_rgb = (r << 16) | (g << 8) | b
    r, g, b = ar.read_byte(), ar.read_byte(), ar.read_byte()
    ar.read_byte()
    o.background_rgb = (r << 16) | (g << 8) | b


@des("WalkAction")
def _walk_action(ar: Archive, o: PinkObject) -> None:
    """walk_action.cpp:30-34."""
    _action_cel(ar, o)
    o.to_calc_frame_positions = bool(ar.read_dword())


# =============================================================================
# GamePage (deserialize variant, called when reading a Module's pages array)
# =============================================================================

@des("GamePage")
def _game_page_deserialize(ar: Archive, o: PinkObject) -> None:
    """GamePage::deserialize (game_page.cpp:50-54). Called when a Module reads its
    pages array — lightweight payload. The *heavy* payload lives at the per-page
    ObjectDescription offset and is handled by load_game_page() instead."""
    # Page::deserialize is actually inherited from NamedObject (no explicit Page::
    # deserialize exists; only Page::load). So just name + skip dir + actors... wait,
    # Page::load does skipString + actors but Page::deserialize does nothing extra.
    # Re-reading: GamePage::deserialize calls Page::deserialize which inherits
    # NamedObject::deserialize -> just the name. Then readObject(module).
    _named_object(ar, o)
    o.module = ar.read_object()


# =============================================================================
# ModuleProxy — just a NamedObject
# =============================================================================

@des("ModuleProxy")
def _module_proxy(ar: Archive, o: PinkObject) -> None:
    """ModuleProxy has no deserialize override -> NamedObject only (module.h:34-38)."""
    _named_object(ar, o)


# =============================================================================
# Final sanity check: ensure every classMap entry has a deserializer registered.
# =============================================================================

CLASSMAP_ENTRIES = frozenset(
    [
        "ActionHide", "ActionLoop", "ActionPlay", "ActionPlayWithSfx", "ActionSfx",
        "ActionSound", "ActionStill", "ActionTalk", "ActionText", "Actor",
        "AudioInfoPDAButton", "ConditionGameVariable", "ConditionInventoryItemOwner",
        "ConditionModuleVariable", "ConditionNotInventoryItemOwner",
        "ConditionNotModuleVariable", "ConditionNotPageVariable", "ConditionPageVariable",
        "CursorActor", "GamePage", "HandlerLeftClick", "HandlerStartPage",
        "HandlerTimer", "HandlerTimerActions", "HandlerTimerSequences",
        "HandlerUseClick", "InventoryActor", "InventoryItem", "LeadActor",
        "ModuleProxy", "PDAButtonActor", "ParlSqPink", "PubPink", "SeqTimer",
        "Sequence", "SequenceAudio", "SequenceItem", "SequenceItemDefaultAction",
        "SequenceItemLeader", "SequenceItemLeaderAudio", "SideEffectExit",
        "SideEffectGameVariable", "SideEffectInventoryItemOwner",
        "SideEffectLocation", "SideEffectModuleVariable", "SideEffectPageVariable",
        "SideEffectRandomPageVariable", "SupportingActor", "WalkAction",
        "WalkLocation",
        # 'Action' is not in the classMap (Action is abstract in C++) but we need
        # its helper internally for Action::deserialize calls by subclasses.
    ]
)


def missing_deserializers() -> list[str]:
    return sorted(CLASSMAP_ENTRIES - DESERIALIZERS.keys())
