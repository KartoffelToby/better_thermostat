import { describe, expect, test } from "bun:test";
import { angleOf, dragged, grabbed, isHome, released, sentHome, standing, turnAfter, type Turn } from "../src/diorama/turn";
import { cameraAt, sees } from "../src/diorama/view";
import scene from "../src/diorama/model/scene.json";

const run = (turn: Turn, count: number): Turn => {
  let now = turn;
  for (let frame = 0; frame < count * 60; frame++) now = turnAfter(now, 1 / 60);
  return now;
};
const pulled = (share: number, turn = standing) => {
  let now = grabbed(turn);
  for (let step = 0; step < 10; step++) now = turnAfter(dragged(now, { x: share / 10, y: 0 }), 1 / 60);
  return now;
};
const near = (place: readonly number[], other: readonly number[]) =>
  place.forEach((value, axis) => expect(value).toBeCloseTo(other[axis]!, 6));

describe("the turntable", () => {
  test("starts exactly where the picture was taken, because the picture is there first", () => {
    const { at, aim } = cameraAt(angleOf(standing));
    near(at, scene.camera.at);
    near(aim, scene.camera.aim);
  });

  test("sways a little until somebody takes hold of it", () => {
    const [swaying, touched] = [run(standing, 4), run(released(grabbed(run(standing, 4))), 4)];
    expect(Math.abs(angleOf(swaying).around)).toBeGreaterThan(0.01);
    expect(Math.abs(angleOf(run(swaying, 1)).around - angleOf(swaying).around)).toBeGreaterThan(0.001);
    expect(angleOf(run(touched, 1)).around).toBeCloseTo(angleOf(touched).around, 4);
  });

  test("does not jump when somebody takes hold of it", () => {
    const swaying = run(standing, 4);
    expect(angleOf(grabbed(swaying)).around).toBeCloseTo(angleOf(swaying).around, 6);
  });

  test("follows the finger", () => {
    expect(angleOf(pulled(0.25)).around).toBeCloseTo(-Math.PI / 4, 1);
    expect(angleOf(pulled(-0.25)).around).toBeCloseTo(Math.PI / 4, 1);
  });

  test("keeps turning when it is let go, and comes to rest", () => {
    const let_go = released(pulled(0.25));
    const later = run(let_go, 0.5);
    expect(angleOf(later).around).toBeLessThan(angleOf(let_go).around - 0.05);
    expect(run(let_go, 6)).toEqual(run(let_go, 7));
  });

  test("stays put when it is held still before it is let go", () => {
    const held = run(pulled(0.25), 0.5);
    expect(angleOf(run(released(held), 2)).around).toBeCloseTo(angleOf(held).around, 3);
  });

  test("goes back the short way before the film starts", () => {
    const twice = released(pulled(1, released(pulled(1, released(pulled(0.7))))));
    const home = run(sentHome(twice, true), 2);
    near(cameraAt(angleOf(home)).at, scene.camera.at);
    const first = turnAfter(sentHome(twice, true), 1 / 60);
    expect(Math.abs(angleOf(first).around)).toBeLessThanOrEqual(Math.PI);
  });
});

describe("the way back to the film", () => {
  test("is short, so that the film does not have to wait", () => {
    const turned = released(pulled(0.9));
    expect(isHome(sentHome(turned, true))).toBe(false);
    expect(isHome(run(sentHome(turned, true), 0.8))).toBe(true);
    expect(isHome(run(sentHome(run(standing, 4), true), 0.3))).toBe(true);
  });

  test("only counts while the film asks for it", () => {
    expect(isHome(standing)).toBe(false);
  });
});

describe("the camera", () => {
  test("never goes below the floor or straight above the room", () => {
    for (const y of [-5, 5]) {
      let turn = grabbed(standing);
      for (let step = 0; step < 50; step++) turn = turnAfter(dragged(turn, { x: 0, y: y / 10 }), 1 / 60);
      const { at, aim } = cameraAt(angleOf(turn));
      const steep = Math.atan2(at[2] - aim[2], Math.hypot(at[0] - aim[0], at[1] - aim[1]));
      expect(at[2]).toBeGreaterThan(1);
      expect(steep).toBeLessThan(1.2);
    }
  });

  test("keeps its distance", () => {
    const far = ({ at, aim }: ReturnType<typeof cameraAt>) => Math.hypot(...at.map((value, axis) => value - aim[axis]!));
    expect(far(cameraAt({ around: 2, above: 0.3 }))).toBeCloseTo(far(cameraAt({ around: 0, above: 0 })), 6);
  });
});

describe("a tap", () => {
  const box = { width: 1600, height: 900 };
  const seen = (x: number, y: number) => sees({ x, y }, box, { around: 0, above: 0 });

  test("finds the window, the radiator and the lamp where the picture shows them", () => {
    expect(seen(935, 285)).toBe("window");
    expect(seen(945, 408)).toBe("radiator");
    expect(seen(1240, 270)).toBe("lamp");
  });

  test("finds nothing beside them", () => {
    expect(seen(200, 200)).toBeUndefined();
    expect(seen(1000, 540)).toBeUndefined();
  });

  test("finds them in a window that cuts the picture off", () => {
    const narrow = { width: 1280, height: 900 };
    expect(sees({ x: 935 - 320 * 0.9, y: 285 }, narrow, { around: 0, above: 0 })).toBe("window");
  });

  test("finds the window at another place once the room has turned", () => {
    expect(sees({ x: 935, y: 285 }, box, { around: Math.PI / 2, above: 0 })).not.toBe("window");
  });
});
