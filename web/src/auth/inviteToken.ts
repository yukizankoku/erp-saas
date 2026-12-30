import { hashToken } from "./hashToken";

export const INVITE_PATH = "/accept-invite";

/** Token undangan. Tetap ada selama penerima masuk lewat halaman login. */
const token = hashToken(INVITE_PATH);
export const captureInviteToken = token.capture;
export const takeInviteToken = token.take;
export const clearInviteToken = token.clear;
