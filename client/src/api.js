const configuredApiUrl = import.meta.env.VITE_API_BASE_URL?.trim();

if (import.meta.env.PROD && !configuredApiUrl) {
  throw new Error('VITE_API_BASE_URL must be set for production builds.');
}

// Keep local development working without requiring a local .env file.
const apiBaseUrl = configuredApiUrl || 'http://localhost:5000';
export const API_URL = apiBaseUrl.replace(/\/+$/, '');
