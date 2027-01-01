/**
 * Turns the finished frames of a shot into video with ffmpeg: the reel that
 * scrolling winds on, and the clip that plays on phones.
 */
import { spawnSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { square } from "../src/story/framing";
import { framesPerKey, writeReel, type Frame } from "../src/story/reel";
import { clipFrames, clipFramesPerSecond, clipSteps } from "../src/story/timeline";

/** The frames in the folder of a shot, as `pack.ts` names them. */
export const numbered = "%03d.png";

const reelSize = { best: 19, worst: 28, bytes: 2_000_000 };

/** The frames have 16 bits. A fine pattern hides the steps that are left with 8, which show in the dark as rings. */
const asVideo = "scale=out_color_matrix=bt709:out_range=tv:sws_dither=bayer,format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709";
const x264 = ["-c:v", "libx264", "-profile:v", "high", "-preset", "veryslow", "-aq-mode", 3];

function ffmpeg(...wishes: (string | number)[]): void {
  const { status, stderr, error } = spawnSync("ffmpeg", ["-v", "error", "-y", ...wishes.map(String)], { encoding: "utf8" });
  if (status !== 0) throw new Error(`ffmpeg failed. ${error?.message ?? stderr}`);
}

/** Every frame of the stream starts with this mark, because `aud=insert` puts it there. */
const mark = Buffer.from([0, 0, 0, 1, 9]);

function framesIn(stream: Buffer): Frame[] {
  const starts: number[] = [];
  for (let at = stream.indexOf(mark); at >= 0; at = stream.indexOf(mark, at + mark.length)) starts.push(at);
  return starts.map((start, index) => ({ index, data: new Uint8Array(stream.subarray(start, starts[index + 1])) }));
}

/**
 * Packs the frames as well as the size of a reel allows: a shot has to load
 * while the visitor reads the one before. No frame waits for a later one, so that
 * the browser can show each of them at once.
 */
export function makeReel(folder: string): { reel: Uint8Array; quality: number } {
  const stream = join(folder, "reel.h264");
  for (let quality = reelSize.best; ; quality++) {
    ffmpeg("-framerate", 30, "-i", join(folder, numbered), "-vf", asVideo, ...x264, "-level", "4.0", "-crf", quality, "-bf", 0, "-g", framesPerKey, "-keyint_min", framesPerKey, "-sc_threshold", 0, "-bsf:v", "h264_metadata=aud=insert", "-f", "h264", stream);
    const reel = writeReel(framesIn(readFileSync(stream)));
    if (reel.length <= reelSize.bytes) return { reel, quality };
    if (quality >= reelSize.worst) throw new Error(`A reel stays larger than ${reelSize.bytes} bytes. Calm the shot down.`);
  }
}

/** The last frame has no neighbour behind it, so it stands there twice. */
const tween = `tpad=stop_mode=clone:stop=1,minterpolate=fps=${clipFramesPerSecond}:mi_mode=mci:mc_mode=aobmc:me_mode=bidir:me=epzs:vsbmc=1:scd=none`;

/** Cuts a square out of the film, `left` pixels from its edge, and calculates a frame between every two so that it runs smoothly. */
export function makeClip(folder: string, left: number, file: string): void {
  const cut = `crop=${square.width}:${square.height}:${left}:0`;
  ffmpeg("-framerate", clipFramesPerSecond / clipSteps, "-i", join(folder, numbered), "-vf", `${cut},${tween},${asVideo}`, "-frames:v", clipFrames, ...x264, "-crf", 22, "-maxrate", "2200k", "-bufsize", "3600k", "-movflags", "+faststart", file);
}
