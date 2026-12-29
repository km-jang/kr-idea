/* 오프라인 지원: 네트워크 우선, 실패 시 캐시 (마지막 데이터 열람 가능) */
const PREFIX = "kr-idea-";   // 같은 주소(km-jang.github.io)의 다른 앱 저장분은 건드리지 않는다
const CACHE = PREFIX + "v2";

self.addEventListener("install", () => self.skipWaiting());

self.addEventListener("activate", e => {
  e.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k.startsWith(PREFIX) && k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  // 조회 구분값(?t=시각)을 떼고 저장한다. 그대로 두면 방문마다 사본이 쌓인다
  const key = url.origin + url.pathname;
  e.respondWith(
    fetch(e.request)
      .then(res => {
        if (res.ok) {   // 오류 응답이 마지막 정상 자료를 덮지 않게
          const copy = res.clone();
          caches.open(CACHE).then(c => c.put(key, copy));
        }
        return res;
      })
      .catch(() => caches.open(CACHE).then(c => c.match(key)))
  );
});
