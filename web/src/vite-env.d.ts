/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** `off` runs `pnpm dev` without the mock API. */
  readonly VITE_MOCKS?: string;
  /** Where the emoji picker reads its data, set by the build (`vite.config.ts`). */
  readonly VITE_EMOJI_DATA: string;
}
