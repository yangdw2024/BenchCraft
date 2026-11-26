/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_REPO_SLUG?: string;
  readonly VITE_GITHUB_REPO?: string;
  readonly VITE_BASE_PATH?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
