function youtubeWatchId(address) {
  if (!address) return null;
  const url = new URL(address);
  if (url.origin !== "https://www.youtube.com" || url.pathname !== "/watch") return null;
  const id = url.searchParams.get("v");
  return id && /^[A-Za-z0-9_-]{11}$/.test(id) ? id : null;
}
