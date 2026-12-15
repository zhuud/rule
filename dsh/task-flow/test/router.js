export function matchRoute(routes, pathname) {
  const exact = routes.find((route) => route.kind === 'exact' && route.path === pathname);
  if (exact) return exact;
  let best;
  for (const route of routes) {
    if (route.kind !== 'prefix') continue;
    if (pathname !== route.path && !pathname.startsWith(route.path + '/')) continue;
    if (!best || route.path.length > best.path.length) best = route;
  }
  return best;
}
