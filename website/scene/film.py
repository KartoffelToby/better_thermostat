"""Build the room and film it.

Every step is a command of its own:

    blender --background --factory-startup --python scene/film.py -- <folder> build
    blender --background --factory-startup --python scene/film.py -- <folder> film
    blender --background --factory-startup --python scene/film.py -- <folder> states
    blender --background --factory-startup --python scene/film.py -- <folder> details
    blender --background --factory-startup --python scene/film.py -- <folder> record

The folder needs the scans in ``<folder>/scans``, see ``fetch.ts``. ``build``
writes the room to ``<folder>/room.blend``. ``film`` renders the frames that are
missing in ``<folder>/frames``, so it can be stopped and started again.
``states`` renders the model for the visitor to play with, ``details`` the pictures
of the single things. ``record`` writes down
what every frame shows and where the page can put its labels.
"""

import argparse
from base64 import b64encode
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).parent))

import air
from bpy_extras.object_utils import world_to_camera_view
import devices
import diorama
import extras
import heat
from lamps import leave_dark, softbox, winter_sky
from lighting import light_up
import materials
import room
from shots import DETAILS, PINS, READABLE, STATES, Shot, State, View, shots
import thermal

NUMBERS = ("18", "20", "21", "22", "23", "–")
DISPLAYS = ("heating", "idle", "boost", "away", "sleep", "airing", "summer")
"""What the display can show, see ``display.ts``."""

SENSOR_NUMBERS = ("18.0", "19.0", "21.0")
BESIDE_THE_CRYSTAL = (
    "wall window",
    "reveal",
    "frame",
    "left wing",
    "right wing",
    "left seal",
    "right seal",
    "sill",
    "curtain",
    "rail",
    "contact",
    "handle",
    "crystal",
    "snow on the sill",
)
"""So close to the crystal its rainbow would only be a glare."""

OPEN_FROM = 4
"""The sensor on the window reports after so many degrees."""
EVENING_TINT = (0.36, 0.56, 1.0)
LOGO = Path(__file__).parents[2] / "assets/logo.png"
CONTRAST = "AgX - Medium High Contrast"


def arguments() -> argparse.Namespace:
    """Read what the command line asks for."""
    parser = argparse.ArgumentParser(prog="film.py")
    parser.add_argument("folder", type=Path)
    parser.add_argument(
        "task", choices=("build", "film", "states", "details", "record")
    )
    parser.add_argument("--shots", nargs="*", default=list(shots))
    parser.add_argument("--states", nargs="*", default=list(STATES))
    parser.add_argument(
        "--frames",
        type=int,
        default=109,
        help="frames of each shot, as many as in timeline.ts",
    )
    parser.add_argument(
        "--at", type=float, nargs="*", help="only these shares of a shot, for a look"
    )
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--samples", type=int, default=48)
    parser.add_argument("--card", action="store_true", help="render on an NVIDIA card")
    parser.add_argument(
        "--textures",
        default="2048",
        help="the largest side of a texture on the card. 1024 is enough from far away and leaves room for others",
    )
    parser.add_argument(
        "--part",
        default="1/1",
        help="2/3 renders the second of three parts, for several processes",
    )
    return parser.parse_args(sys.argv[sys.argv.index("--") + 1 :])


def display(folder: Path, shows: str) -> Path:
    """Return the picture of the original cards that ``display.ts`` has taken."""
    picture = folder / f"screen-{shows}.png"
    if not picture.exists():
        raise FileNotFoundError(
            f"{picture} is missing. Take it with: bun scene/display.ts {folder}"
        )
    return picture


def drawn(name: str, folder: Path) -> Path:
    """Turn a drawing of this folder into a picture for a texture."""
    picture = folder / f"{name}.png"
    drawing = folder / f"{name}.svg"
    drawing.write_text(
        (Path(__file__).parent / f"{name}.svg")
        .read_text()
        .replace("LOGO", b64encode(LOGO.read_bytes()).decode())
    )
    if not picture.exists():
        code = "const [from, to] = process.argv.slice(1); await (await import('sharp')).default(from, { density: 110 }).png().toFile(to);"
        subprocess.run(
            ["bun", "-e", code, str(drawing), str(picture)],
            check=True,
            cwd=Path(__file__).parent,
        )
    return picture


def build(folder: Path) -> None:
    """Build the room with two valves in the same place: a whole one and one that is cut open."""
    materials.scans = folder / "scans"
    room.SCREEN, room.ART = display(folder, "heating"), drawn("art", folder)
    room.LOGO = LOGO
    bpy.ops.wm.read_factory_settings(use_empty=True)
    room.build()
    lacquer = materials.plain(
        "radiator lacquer", "#e6e4de", 0.3, coat=0.3, grain=0.00003, grain_size=420
    )
    devices.radiator(lacquer)
    heat.build(lacquer)
    devices.room_sensor(room.SENSOR, 200, SENSOR_NUMBERS)
    metal = devices.metals()
    face = devices.face()
    for number in NUMBERS:
        devices.number_on(face, number)
    for name, cut_open in (("whole", False), ("cut open", True)):
        before = set(bpy.data.objects)
        devices.valve(metal, cut_open)
        devices.thermostat(metal, cut_open)
        if cut_open:
            devices.water()
            devices.bubbles()
            devices.closing_part(metal)
        _gather(name, before)
    for name, make in (
        ("walls", lambda: room.walls(room.LEFT, room.FRONT, room.CEILING)),
        ("open sides", room.open_sides),
        ("model", diorama.build),
        ("winter", diorama.winter_garden),
        ("summer", diorama.summer_garden),
        *extras.EXTRAS.items(),
    ):
        before = set(bpy.data.objects)
        make()
        _gather(name, before)
    leave_dark(
        bpy.data.objects["rainbow"],
        *(
            thing
            for thing in bpy.data.objects
            if thing.name.startswith(BESIDE_THE_CRYSTAL)
        ),
    )
    for shows in DISPLAYS:
        file = str(display(folder, shows))
        bpy.data.images.load(file, check_existing=True).use_fake_user = True
    air.build()
    thermal.camera_film()
    winter_sky(str(materials.scans / "snowy_park_01.hdr"), 0.16, 150, EVENING_TINT)
    bpy.ops.file.pack_all()
    bpy.ops.wm.save_as_mainfile(filepath=str(folder / "room.blend"), compress=False)


def _gather(name: str, before: set[bpy.types.Object]) -> None:
    """Put everything that is new into a collection of its own, which a shot can hide."""
    version = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(version)
    for thing in set(bpy.data.objects) - before:
        bpy.context.scene.collection.objects.unlink(thing)
        version.objects.link(thing)


def between(view: View, other: View, share: float) -> View:
    """Return the view on the way from one to another."""

    def mix(one: object, two: object) -> object:
        if isinstance(one, tuple):
            return tuple(mix(a, b) for a, b in zip(one, two, strict=True))
        return one + (two - one) * share

    return View(
        **{name: mix(value, getattr(other, name)) for name, value in vars(view).items()}
    )


def look(view: View) -> bpy.types.Object:
    """Set the camera up."""
    camera = bpy.context.scene.camera
    if camera is None:
        camera = bpy.data.objects.new("camera", bpy.data.cameras.new("camera"))
        bpy.context.scene.collection.objects.link(camera)
        bpy.context.scene.camera = camera
    at, aim = Vector(view.at), Vector(view.aim)
    turn = (aim - at).to_track_quat("-Z", "Y")
    camera.location, camera.rotation_euler = at, turn.to_euler()
    lens = camera.data
    lens.sensor_width, lens.lens, lens.shift_x = 36, view.lens, -view.aside
    lens.clip_start = 0.01
    lens.dof.use_dof = True
    lens.dof.focus_distance = (turn.inverted() @ (Vector(view.sharp) - at)).z * -1
    lens.dof.aperture_fstop = view.stop
    lens.dof.aperture_blades = 9
    lens.dof.aperture_rotation = 0.3
    return camera


def set_up(state: State, time: float, cut_open: bool) -> None:
    """Bring the room into a state."""
    data = bpy.data
    light_up(state)
    data.worlds["winter"].node_tree.nodes["Background"].inputs[
        "Strength"
    ].default_value = 0.16 * state.sky
    for number in NUMBERS:
        data.objects[f"valve {number}"].hide_render = number != state.valve_shows
    for number in SENSOR_NUMBERS:
        data.objects[f"sensor {number}"].hide_render = number != state.sensor_shows
    materials.brightness_of(data.materials["digits"]).default_value = 4 * state.display
    leds = [data.materials[f"led {index:02}"] for index in range(devices.LEDS)]
    devices.light_up(
        devices.Face(data.materials["digits"], leds), state.lit, 5 * state.display
    )
    screen = data.materials["tablet screen"].node_tree.nodes["Image Texture"]
    screen.image = data.images[f"screen-{state.card}.png"]
    data.objects["wing"].rotation_euler.z = state.wing * 3.14159 / 180
    materials.brightness_of(data.materials["contact light"]).default_value = (
        14 if state.wing > OPEN_FROM else 0.4
    )
    air.let_it_snow(time, state.model)
    air.blow_in(time, state.draught)
    air.warm_air(time, state.reach, state.warm_air, 1.5 if state.model else 1.0)
    air.send_signal(state.signal)
    heat.show(0.0 if state.thermal else min(1.0, 1.3 * state.warm_air), time)
    data.collections["walls"].hide_render = state.model
    data.collections["open sides"].hide_render = (
        state.model and not state.seen_from_outside
    )
    data.collections["model"].hide_render = not state.model
    data.collections["winter"].hide_render = not state.model or state.summer
    data.collections["summer"].hide_render = not (state.model and state.summer)
    scene = bpy.context.scene
    scene.view_layers[0].material_override = (
        data.materials["thermal"] if state.thermal else None
    )
    scene.view_settings.view_transform = "Standard" if state.thermal else "AgX"
    scene.view_settings.look = "None" if state.thermal else CONTRAST
    if state.model:
        data.worlds["winter"].node_tree.nodes["Background"].inputs[
            "Strength"
        ].default_value = 0
    for thing in data.objects:
        if thing.name.startswith(("far window", "snow on the sill")):
            thing.hide_render = state.model and (
                state.summer or thing.name.startswith("far window")
            )
        elif thing.name.endswith(" sky"):
            thing.hide_render = state.seen_from_outside
            thing.scale.z = state.horizon
        elif thing.name.startswith("flake "):
            thing.hide_render = state.summer
    data.collections["whole"].hide_render = cut_open
    data.collections["cut open"].hide_render = not cut_open
    if cut_open:
        data.objects["closing part"].location.y = -devices.LIFT * state.open
        devices.move_bubbles(state.flow)
        for name, warmth in (("water before", 1.0), ("water behind", state.behind)):
            devices.heat_of(data.materials[name]).inputs[
                "Factor"
            ].default_value = warmth


def camera_film(scene: bpy.types.Scene, wish: argparse.Namespace) -> None:
    """Set the renderer up."""
    render, cycles = scene.render, scene.cycles
    render.engine = "CYCLES"
    render.resolution_x, render.resolution_y = wish.width, round(wish.width * 9 / 16)
    render.image_settings.file_format, render.image_settings.color_depth = "PNG", "16"
    render.use_persistent_data = True
    cycles.samples, cycles.use_adaptive_sampling, cycles.adaptive_threshold = (
        wish.samples,
        True,
        0.03,
    )
    cycles.use_denoising, cycles.denoiser = True, "OPENIMAGEDENOISE"
    cycles.denoising_prefilter, cycles.denoising_quality = "FAST", "BALANCED"
    cycles.caustics_reflective = cycles.caustics_refractive = False
    (
        cycles.max_bounces,
        cycles.diffuse_bounces,
        cycles.glossy_bounces,
        cycles.transmission_bounces,
    ) = 8, 4, 4, 6
    cycles.sample_clamp_indirect = 6
    cycles.use_light_tree = True
    if wish.card:
        scene.render.use_simplify = True
        cycles.texture_limit_render = wish.textures
        preferences = bpy.context.preferences.addons["cycles"].preferences
        preferences.compute_device_type = "OPTIX"
        for device in preferences.get_devices_for_type("OPTIX"):
            device.use = device.type == "OPTIX"
        cycles.device = "GPU"
        cycles.denoising_use_gpu = int(wish.textures) < 2048


def film(folder: Path, wish: argparse.Namespace) -> None:
    """Render the frames that are missing."""
    part, parts = (int(number) for number in wish.part.split("/"))
    bpy.ops.wm.open_mainfile(filepath=str(folder / "room.blend"))
    camera_film(bpy.context.scene, wish)
    for name in wish.shots:
        files = folder / "frames" / name
        if wish.at is not None:
            frames = {files / f"at-{share:.2f}.png": share for share in wish.at}
        else:
            shares = shares_of(wish.frames)[part - 1 :: parts]
            numbers = range(part - 1, wish.frames, parts)
            frames = {
                files / f"{number:03}.png": share
                for number, share in zip(numbers, shares, strict=True)
            }
            frames = {
                file: share for file, share in frames.items() if not file.exists()
            }
        shoot(shots[name], frames)


def states(folder: Path, wish: argparse.Namespace) -> None:
    """Render the model in every state that the visitor can switch to."""
    bpy.ops.wm.open_mainfile(filepath=str(folder / "room.blend"))
    camera_film(bpy.context.scene, wish)
    first = shots["start"]
    for name, state in STATES.items():
        file = folder / "states" / f"{name}.png"
        if name in wish.states and not file.exists():
            shot = replace(first, state=lambda _, state=state: state)
            shoot(shot, {file: 0.0})


def details(folder: Path, wish: argparse.Namespace) -> None:
    """Render the pictures of the single things."""
    bpy.ops.wm.open_mainfile(filepath=str(folder / "room.blend"))
    camera_film(bpy.context.scene, wish)
    bpy.context.scene.render.resolution_y = round(wish.width * 3 / 4)
    for name, shot in DETAILS.items():
        file = folder / "details" / f"{name}.png"
        if not file.exists():
            shoot(shot, {file: 0.5})
    for language, names in READABLE.items():
        speak(language, folder)
        for name in names:
            file = folder / "details" / f"{name}.{language}.png"
            if not file.exists():
                shoot(DETAILS[name], {file: 0.5})


def speak(language: str, folder: Path) -> None:
    """Let the display in the room show the cards in another language."""
    for image in list(bpy.data.images):
        if image.name.startswith("screen-"):
            if image.packed_file:
                image.unpack(method="REMOVE")
            image.filepath = str(
                display(
                    folder,
                    f"{Path(image.name).stem.removeprefix('screen-')}.{language}",
                )
            )
            image.reload()


def shares_of(frames: int) -> list[float]:
    """Return the share of the shot at which each frame stands."""
    return [index / (frames - 1) for index in range(frames)]


def shoot(shot: Shot, frames: dict[Path, float]) -> None:
    """Render frames of one shot. Each file belongs to a share of it."""
    scene = bpy.context.scene
    scene.view_settings.exposure = shot.exposure
    more = [
        softbox(
            lamp.name,
            lamp.at,
            lamp.aim,
            lamp.size,
            lamp.power,
            lamp.kelvin,
            lamp.mirrored,
        )
        for lamp in shot.lamps
    ]
    extras.show(shot.extras)
    for file, share in frames.items():
        look(between(shot.start, shot.end, shot.way(share)))
        set_up(shot.state(share), 3 + 2.4 * share, shot.cut_open)
        unfinished = file.with_suffix(".part.png")
        scene.render.filepath = str(unfinished)
        bpy.ops.render.render(write_still=True)
        unfinished.replace(file)
    for lamp in more:
        bpy.data.objects.remove(lamp)


def record(folder: Path, wish: argparse.Namespace) -> None:
    """Write down what every frame shows and where the labels stand, for ``pack.ts``."""
    bpy.ops.wm.read_factory_settings(use_empty=True)
    render = bpy.context.scene.render
    render.resolution_x, render.resolution_y = wish.width, round(wish.width * 9 / 16)
    notes = {}
    for name, shot in shots.items():
        states = [shot.state(share) for share in shares_of(wish.frames)]
        places = [
            labels_in(look(between(shot.start, shot.end, shot.way(share))))
            for share in shares_of(wish.frames)
        ]
        notes[name] = {
            "focus": shot.focus,
            "frames": [
                {"shows": vars(state), "places": place}
                for state, place in zip(states, places, strict=True)
            ],
        }
    (folder / "record.json").write_text(json.dumps(notes))


def labels_in(camera: bpy.types.Object) -> dict[str, list[float]]:
    """Return where the places for labels stand in the picture, as shares from its left top corner."""
    bpy.context.view_layer.update()
    places = {}
    for name, place in PINS.items():
        x, y, _ = world_to_camera_view(bpy.context.scene, camera, Vector(place))
        places[name] = [round(x, 4), round(1 - y, 4)]
    return places


wish = arguments()
{
    "build": lambda folder, _: build(folder),
    "film": film,
    "states": states,
    "details": details,
    "record": record,
}[wish.task](wish.folder, wish)
