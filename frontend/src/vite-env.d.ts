/// <reference types="vite/client" />

interface ImportMetaEnv {
   /** API base URL; defaults to http://localhost:8000/api/v1 when unset. */
   readonly VITE_API_BASE_URL?: string
   /** 'false' disables the built-in demo/mock data so calls hit the real API. */
   readonly VITE_USE_MOCK?: string
}

interface ImportMeta {
   readonly env: ImportMetaEnv
}
