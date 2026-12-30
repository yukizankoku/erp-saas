import { loadLocale } from "@erp/i18n";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { captureInviteToken } from "./auth/inviteToken";
import { captureResetToken } from "./auth/resetToken";
import { captureSignupToken } from "./auth/signupToken";
import { initialLocale } from "./i18n-context";
import "./index.css";

captureResetToken();
captureInviteToken();
captureSignupToken();

const root = document.getElementById("root");
if (!root) throw new Error("Elemen #root tidak ditemukan");

// Katalog bahasa non-default dimuat dulu (chunk ter-precache PWA); gagal → tetap render dengan `id`.
void loadLocale(initialLocale())
  .catch((err: unknown) => console.warn("Gagal memuat katalog bahasa", err))
  .finally(() => {
    createRoot(root).render(
      <StrictMode>
        <App />
      </StrictMode>,
    );
  });
