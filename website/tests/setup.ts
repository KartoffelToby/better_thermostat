import { afterAll } from "bun:test";
import { removeTemporarySites } from "./site";

afterAll(removeTemporarySites);
