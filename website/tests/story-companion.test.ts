import { expect, test } from "bun:test";
import { displayOf } from "../src/demo/living-room";
import { companionOf } from "../src/story/companion";
import shown from "../src/story/film/shown.json";
import { framesPerMove } from "../src/story/pins";
import { chapterNames, framesPerShot, type ChapterName } from "../src/story/timeline";

const last = (framesPerShot - 1) / framesPerMove;
const moments = Array.from({ length: last + 1 }, (_, moment) => moment);
const at = (chapter: ChapterName, moment: number) => ({ film: shown[chapter][moment]!, card: companionOf(chapter, shown[chapter][moment]!.sofa) });

test("the notes about the film go on to its last frame", () => {
  for (const name of chapterNames) expect(shown[name]).toHaveLength(moments.length);
});

test("the card appears once Better Thermostat takes over", () => {
  expect(chapterNames.filter((name) => companionOf(name, 20) === undefined)).toEqual(["start", "hot-spot", "valve-shuts", "free"]);
});

test("the display in the room shows the same as the card beside the film", () => {
  const wrong = chapterNames.flatMap((name) =>
    moments.flatMap((moment) => {
      const { film, card } = at(name, moment);
      if (!card) return [];
      const shows = card.preset === "boost" ? "boost" : displayOf(card);
      return film.card === shows ? [] : [`${name}, moment ${moment}: the display says ${film.card}, the card ${shows}`];
    }),
  );
  expect(wrong).toEqual([]);
});

test("nothing glows and no warm air rises while the display says that the heating rests for long", () => {
  for (const { card, warm_air } of chapterNames.flatMap((name) => shown[name])) {
    if (["summer", "away", "airing", "sleep"].includes(card)) expect(warm_air).toBe(0);
  }
});

test("the lamp of the room does not follow the heating", () => {
  for (const name of chapterNames.filter((chapter) => chapter !== "away")) {
    expect(new Set(shown[name].map(({ lamp }) => lamp)).size).toBe(1);
  }
});

test("the card shows the window open while the film does", () => {
  expect(at("airing", 0)).toMatchObject({ film: { wing: 0 }, card: { windowOpen: false } });
  expect(at("airing", last)).toMatchObject({ card: { windowOpen: true, action: "idle" } });
  expect(at("airing", last).film.wing).toBeGreaterThan(40);
});

test("the card stays off as long as the film shows summer", () => {
  for (const moment of moments) expect(at("summer", moment)).toMatchObject({ film: { summer: true, heat: 0 }, card: { callForHeat: false, action: "idle" } });
});

test("away starts with the family at home and ends in the lowered room", () => {
  expect(at("away", 0).card).toMatchObject({ preset: "none", target: 21 });
  expect(at("away", last)).toMatchObject({ film: { lamp: 0, sofa: 16 }, card: { preset: "away", target: 16 } });
});

test("a boost heats until the room is as warm as the preset asks", () => {
  expect(at("boost", 0).card).toMatchObject({ preset: "boost", action: "heating" });
  expect(at("boost", last)).toMatchObject({ film: { sofa: 24 }, card: { preset: "boost", target: 24, action: "idle" } });
});

test("at night the card is in Sleep and as warm as Sleep asks", () => {
  for (const moment of moments) expect(at("night", moment)).toMatchObject({ film: { sofa: 18 }, card: { preset: "sleep", target: 18 } });
});
