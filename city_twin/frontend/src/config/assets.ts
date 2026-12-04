/** Catalog paths stay provider-independent; only HTTP requests get the deployment prefix. */
export function publicAssetUrl(path: string, base = import.meta.env.BASE_URL): string {
  return `${base.endsWith('/') ? base : base + '/'}${path.replace(/^\/+/, '')}`;
}
