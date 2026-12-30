import { hashToken } from "./hashToken";

export const SIGNUP_PATH = "/signup";

/** Token pendaftaran mandiri (ADR 0022). */
const token = hashToken(SIGNUP_PATH);
export const captureSignupToken = token.capture;
export const takeSignupToken = token.take;
export const clearSignupToken = token.clear;
