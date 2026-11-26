/**
 * Resolves the GitHub `owner/repo` slug for repository & Issue Form links.
 * Priority:
 *  1. `import.meta.env.VITE_REPO_SLUG` (injected by GitHub Actions build-deploy.yml)
 *  2. `import.meta.env.VITE_GITHUB_REPO` (legacy env override fallback)
 *  3. Runtime inference on `<owner>.github.io/<repo>/`
 */
export function resolveRepoSlug(): string {
  const configured = (import.meta.env.VITE_REPO_SLUG || import.meta.env.VITE_GITHUB_REPO || '').trim();
  if (configured && configured.includes('/')) {
    return configured.replace(/^\/+|\/+$/g, '');
  }
  if (typeof window !== 'undefined' && window.location.hostname.endsWith('.github.io')) {
    const owner = window.location.hostname.replace(/\.github\.io$/i, '');
    const firstSeg = window.location.pathname.split('/').filter(Boolean)[0];
    if (owner && firstSeg) {
      return `${owner}/${firstSeg}`;
    }
  }
  return '';
}
