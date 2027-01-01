import { codec, framesPerKey, readReel } from "./reel";

const picture: VideoDecoderConfig = {
  codec,
  colorSpace: { primaries: "bt709", transfer: "bt709", matrix: "bt709", fullRange: false },
};

/** One shot of the film, which draws the frame the story asks for. */
export interface Shot {
  /** Starts the download once. A frame counts from the moment it arrives. */
  load(signal: AbortSignal): Promise<void>;
  /** Unpacks the frames around a place, more of them in the direction in which the film moves. */
  prepare(frame: number): void;
  /** Draws the frame, or the nearest one that is there. Says whether there was any. */
  draw(canvas: CanvasRenderingContext2D, frame: number, opacity: number): boolean;
  /** Gives the memory of the unpacked frames back. */
  forget(): void;
}

interface Listeners {
  /** Another frame can be drawn. */
  changed: () => void;
  /** The browser cannot play the film. */
  failed: (reason: unknown) => void;
}

/** Whether the browser can unpack the film. It does not have to: some leave H.264 out. */
export const canPlay = async (): Promise<boolean> => (await VideoDecoder.isConfigSupported(picture).catch(() => undefined))?.supported ?? false;

/**
 * Opens the reel at an address.
 *
 * It always unpacks a whole group: a key and the frames that build on it. A
 * decoder is free to hold frames back until it hears that nothing follows, and
 * after that it has to start at a key again. Whole groups get along with that.
 */
export function openShot(address: string, { changed, failed }: Listeners): Shot {
  const packed: Uint8Array<ArrayBuffer>[] = [];
  const groups = new Map<number, VideoFrame[]>();
  let ended = false;
  let loading: Promise<void> | undefined;
  let decoder: VideoDecoder | undefined;
  let unpacking: number | undefined;
  let place = 0;
  let direction = 1;

  async function download(signal: AbortSignal): Promise<void> {
    const answer = await fetch(address, { signal });
    if (!answer.ok || !answer.body) throw new Error(`${address} answered with ${answer.status}.`);
    for await (const { index, data } of readReel(answer.body)) {
      packed[index] = data;
      if (index % framesPerKey === framesPerKey - 1) unpackNext();
    }
    ended = true;
    unpackNext();
  }

  const hasArrived = (group: number): boolean => packed.length > group * framesPerKey && (ended || packed.length >= (group + 1) * framesPerKey);

  function openDecoder(): VideoDecoder {
    if (decoder?.state === "configured") return decoder;
    const opened = new VideoDecoder({
      output(frame) {
        const group = groups.get(Math.floor(frame.timestamp / framesPerKey));
        if (decoder !== opened || !group) return frame.close();
        group[frame.timestamp % framesPerKey] = frame;
        changed();
      },
      error: failed,
    });
    opened.configure(picture);
    return (decoder = opened);
  }

  /** Unpacks one group after the other, the most urgent first. */
  function unpackNext(): void {
    if (unpacking !== undefined) return;
    const group = wantedAround(place, direction).find((wanted) => !groups.has(wanted) && hasArrived(wanted));
    if (group === undefined) return;
    unpacking = group;
    groups.set(group, []);
    const reader = openDecoder();
    const first = group * framesPerKey;
    packed.slice(first, first + framesPerKey).forEach((data, index) => {
      reader.decode(new EncodedVideoChunk({ type: index === 0 ? "key" : "delta", timestamp: first + index, data }));
    });
    reader
      .flush()
      .catch(() => undefined)
      .finally(() => {
        if (reader !== decoder) return;
        unpacking = undefined;
        unpackNext();
      });
  }

  function drop(group: number): void {
    for (const frame of groups.get(group) ?? []) frame?.close();
    groups.delete(group);
  }

  const at = (frame: number): VideoFrame | undefined => groups.get(Math.floor(frame / framesPerKey))?.[frame % framesPerKey];

  return {
    load(signal) {
      loading ??= download(signal);
      return loading;
    },
    prepare(frame) {
      if (Math.abs(frame - place) > 0.01) direction = Math.sign(frame - place);
      place = frame;
      const wanted = wantedAround(place, direction);
      [...groups.keys()].filter((group) => group !== unpacking && !wanted.includes(group)).forEach(drop);
      unpackNext();
    },
    draw(canvas, frame, opacity) {
      const [before, share] = [Math.floor(frame), frame % 1];
      const drawn = at(before) ?? nearest(groups, frame);
      const after = at(before) && share > 0 ? at(before + 1) : undefined;
      if (!drawn) return false;
      const { width, height } = canvas.canvas;
      canvas.globalAlpha = opacity;
      canvas.drawImage(drawn, 0, 0, width, height);
      if (!after) return true;
      canvas.globalAlpha = opacity * share;
      canvas.drawImage(after, 0, 0, width, height);
      return true;
    },
    forget() {
      if (decoder && decoder.state !== "closed") decoder.close();
      decoder = undefined;
      unpacking = undefined;
      [...groups.keys()].forEach(drop);
    },
  };
}

/** The groups to keep around a place, the most urgent first. */
export function wantedAround(frame: number, direction: number): number[] {
  const here = Math.floor(frame / framesPerKey);
  return [here, here + direction, here + 2 * direction, here - direction].filter((group) => group >= 0);
}

function nearest(groups: ReadonlyMap<number, VideoFrame[]>, frame: number): VideoFrame | undefined {
  const all = [...groups.values()].flat().filter(Boolean);
  return all.toSorted((one, other) => Math.abs(one.timestamp - frame) - Math.abs(other.timestamp - frame))[0];
}
