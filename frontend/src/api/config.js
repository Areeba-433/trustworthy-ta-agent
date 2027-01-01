// src/api/config.js
// Single source of truth for the backend address.
// VITE_API_BASE_URL must be the full base including /api/v1,
// e.g. http://localhost:8000/api/v1
const raw = import.meta.env.VITE_API_BASE_URL;

if (!raw) {
  throw new Error(
    "VITE_API_BASE_URL is not set. Copy frontend/.env.example to frontend/.env and restart the dev server."
  );
}

const API_BASE_URL = raw.replace(/\/+$/, "");

if (!API_BASE_URL.endsWith("/api/v1")) {
  throw new Error(
    `VITE_API_BASE_URL must end with /api/v1 (got "${raw}").`
  );
}

// Origin only, for backend-served files outside /api/v1 (e.g. /uploads/...)
const API_ORIGIN = new URL(API_BASE_URL).origin;

export { API_BASE_URL, API_ORIGIN };