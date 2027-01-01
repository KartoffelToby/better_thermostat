import { displays } from "../demo/living-room";

/** How `scene/live.ts` lays the pictures of the display out, in the order of `displays`. */
export const displaySheet = { columns: 2, rows: displays.length / 2 } as const;
