"""Load a validated creative profile and keep each production's identity stable."""
import hashlib
import json
from pathlib import Path

from .config import Settings
from .contracts import StyleProfile


def default_style() -> StyleProfile:
    return StyleProfile(
        style_id="modo-absurdo", version=1, name="Modo Absurdo",
        visual_style="Surrealismo 3D colorido, colores vivos y personajes originales consistentes.",
        original_characters=[
            "Cactino: cactus verde pequeño con dos ojos de punto, maceta terracota y botas amarillas.",
            "Cubo: robot cúbico celeste pequeño con una antena naranja y ojos blancos redondos.",
        ],
        character_reference_prompt=(
            "Character reference sheet, original 3D cartoon identities, bright colors. "
            "Cactino: a small green cactus with two dot eyes, terracotta pot and yellow boots. "
            "Cubo: a small sky blue cubic robot with one orange antenna and round white eyes. "
            "Plain ivory background. Consistent front and side views. No text, no logos."
        ),
        direction=["Humor visual absurdo para LATAM; poco diálogo y captions cortos."],
        quality_checks=["Preservar la identidad de los personajes recurrentes."],
    )


def load_style(settings: Settings) -> StyleProfile:
    if settings.style_profile_path is None:
        return default_style()
    return StyleProfile.model_validate_json(settings.style_profile_path.read_text(encoding="utf-8"))


def _digest_data(data: dict) -> str:
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def style_digest(profile: StyleProfile) -> str:
    return _digest_data(profile.model_dump(mode="json"))


def style_for_run(settings: Settings, data: dict) -> StyleProfile:
    if "style_profile" in data:
        profile = StyleProfile.model_validate(data["style_profile"])
        expected = data.get("style_profile_sha256")
        # Verify the exact persisted payload, before new optional schema defaults
        # are added. Old snapshots without caption_style retain their original hash.
        if expected is not None and expected != _digest_data(data["style_profile"]):
            raise ValueError("El perfil de estilo congelado no coincide con su hash")
        return profile
    # Existing productions predate profiles and used the original brand. Never
    # switch a partially produced old storyboard to newly configured characters.
    return default_style() if data.get("storyboard") else load_style(settings)


def brand_asset_identity(profile: StyleProfile) -> str:
    # Preserve the existing reference asset and ledger entry for the default brand.
    return "v1" if profile == default_style() else style_digest(profile)


def character_reference(profile: StyleProfile) -> Path | None:
    """Resolve the immutable production still specified by this frozen profile."""
    digest = profile.character_reference_sha256
    if digest is None:
        return None
    image = Path(__file__).parent / "character_references" / f"{digest}.png"
    if not image.is_file() or hashlib.sha256(image.read_bytes()).hexdigest() != digest:
        raise ValueError("No se pudo verificar el fotograma de continuidad del perfil")
    return image
