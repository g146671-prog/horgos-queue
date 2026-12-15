document.documentElement.classList.add('js');

const header = document.querySelector('[data-header]');
const desktopQuery = window.matchMedia('(min-width: 1024px) and (min-aspect-ratio: 1/1)');
const headerHeroVideos = [...document.querySelectorAll('[data-hero-video]')];

function updateHeader() {
  if (!header) return;
  let videoUnderHeader = false;
  if (!desktopQuery.matches) {
    const headerHeight = header.getBoundingClientRect().height;
    const activeVideo = headerHeroVideos.find((video) => video.getAttribute('src'));
    const videoRect = activeVideo?.getBoundingClientRect();
    videoUnderHeader = Boolean(videoRect && videoRect.bottom > 0 && videoRect.top < headerHeight);
  }
  header.classList.toggle('is-scrolled', window.scrollY > 24 && !videoUnderHeader);
}

updateHeader();
window.addEventListener('scroll', updateHeader, { passive: true });

const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
const heroVideos = {
  desktop: document.querySelector('[data-hero-video="desktop"]'),
  mobile: document.querySelector('[data-hero-video="mobile"]'),
};

let heroInView = true;
let userPaused = false;
let manualPlay = false;
const videoToggles = [...document.querySelectorAll('[data-video-toggle]')];

function activeKey() {
  return desktopQuery.matches ? 'desktop' : 'mobile';
}

function activeVideo() {
  return heroVideos[activeKey()];
}

function shouldPlayVideo() {
  return heroInView && !userPaused && (!reduceMotion.matches || manualPlay);
}

function updateVideoToggles() {
  const playing = shouldPlayVideo();
  const label = playing ? 'Приостановить видео' : 'Воспроизвести видео';
  for (const button of videoToggles) {
    button.setAttribute('aria-label', label);
    button.setAttribute('title', label);
    const use = button.querySelector('use');
    if (use) use.setAttribute('href', playing ? '#i-pause' : '#i-play');
  }
}

function syncPlayback() {
  const active = activeVideo();
  const otherKey = activeKey() === 'desktop' ? 'mobile' : 'desktop';
  if (heroVideos[otherKey]) heroVideos[otherKey].pause();
  if (!active) {
    updateVideoToggles();
    return;
  }
  if (!shouldPlayVideo()) {
    active.pause();
    updateVideoToggles();
    return;
  }
  active.muted = true;
  const promise = active.play();
  if (promise && typeof promise.catch === 'function') {
    promise.catch(() => {});
  }
  updateVideoToggles();
}

function prepareActiveVideo() {
  const key = activeKey();
  const active = heroVideos[key];
  const other = heroVideos[key === 'desktop' ? 'mobile' : 'desktop'];

  if (other) {
    other.pause();
    if (other.hasAttribute('src')) {
      other.removeAttribute('src');
      other.load();
    }
  }
  if (!active) return;

  const source = active.dataset.src;
  if (source && active.getAttribute('src') !== source) {
    active.setAttribute('src', source);
  }
  active.load();
  syncPlayback();
  updateHeader();
}

for (const button of videoToggles) {
  button.addEventListener('click', () => {
    const active = activeVideo();
    if (!active) return;
    if (!active.paused) {
      userPaused = true;
      manualPlay = false;
    } else {
      userPaused = false;
      manualPlay = true;
    }
    syncPlayback();
  });
}

prepareActiveVideo();

desktopQuery.addEventListener?.('change', prepareActiveVideo);
reduceMotion.addEventListener?.('change', syncPlayback);

if ('IntersectionObserver' in window) {
  const hero = document.getElementById('hero');
  if (hero) {
    const observer = new IntersectionObserver(
      (entries) => {
        heroInView = entries.some((entry) => entry.isIntersecting);
        syncPlayback();
      },
      { threshold: 0.12 },
    );
    observer.observe(hero);
  }
}

/* ---------- Услуги: вкладки ---------- */

function initTabs() {
  const tablist = document.querySelector('[data-tabs]');
  if (!tablist) return;

  const tabs = [...tablist.querySelectorAll('[role="tab"]')];

  function activate(tab, focusTab = false) {
    for (const item of tabs) {
      const selected = item === tab;
      item.classList.toggle('is-active', selected);
      item.setAttribute('aria-selected', selected ? 'true' : 'false');
      item.tabIndex = selected ? 0 : -1;
      const panel = document.getElementById(item.getAttribute('aria-controls'));
      if (panel) panel.hidden = !selected;
    }
    if (focusTab) tab.focus();
  }

  tabs.forEach((tab, index) => {
    tab.addEventListener('click', () => activate(tab));
    tab.addEventListener('keydown', (event) => {
      let nextIndex = null;
      if (event.key === 'ArrowRight') nextIndex = (index + 1) % tabs.length;
      else if (event.key === 'ArrowLeft') nextIndex = (index - 1 + tabs.length) % tabs.length;
      else if (event.key === 'Home') nextIndex = 0;
      else if (event.key === 'End') nextIndex = tabs.length - 1;
      if (nextIndex === null) return;
      event.preventDefault();
      activate(tabs[nextIndex], true);
    });
  });
}

/* ---------- Услуги: вертикальный аккордеон ---------- */

function initServiceAccordion() {
  const items = [...document.querySelectorAll('[data-service]')];
  if (!items.length) return;

  function setItemState(item, open) {
    const button = item.querySelector('.service-item__summary');
    if (!button) return;
    const panel = document.getElementById(button.getAttribute('aria-controls'));
    const label = button.querySelector('.service-item__more-label');
    if (!panel) return;

    item.classList.toggle('is-open', open);
    button.setAttribute('aria-expanded', open ? 'true' : 'false');
    panel.hidden = !open;
    if (label) label.textContent = open ? 'Свернуть' : 'Подробнее';
  }

  items.forEach((item) => {
    const button = item.querySelector('.service-item__summary');
    if (!button) return;
    button.addEventListener('click', () => {
      const willOpen = !item.classList.contains('is-open');
      if (willOpen) {
        for (const other of items) {
          if (other !== item && other.classList.contains('is-open')) {
            setItemState(other, false);
          }
        }
      }
      setItemState(item, willOpen);
    });
  });
}

/* ---------- Услуги: фотокарусели ---------- */

function initCarousels() {
  const carousels = [...document.querySelectorAll('[data-carousel]')];
  if (!carousels.length) return;

  for (const carousel of carousels) {
    const viewport = carousel.querySelector('[data-carousel-viewport]');
    if (!viewport) continue;
    const slides = [...viewport.querySelectorAll('.service-carousel__slide')];
    if (slides.length < 2) continue;

    const dots = [...carousel.querySelectorAll('[data-carousel-dot]')];
    const prevButton = carousel.querySelector('[data-carousel-prev]');
    const nextButton = carousel.querySelector('[data-carousel-next]');

    let index = 0;
    let scrollFrame = 0;

    function setActiveDot(nextIndex) {
      index = Math.max(0, Math.min(slides.length - 1, nextIndex));
      dots.forEach((dot, dotIndex) => {
        const active = dotIndex === index;
        dot.classList.toggle('is-active', active);
        if (active) dot.setAttribute('aria-current', 'true');
        else dot.removeAttribute('aria-current');
      });
    }

    function scrollToIndex(nextIndex, behavior = reduceMotion.matches ? 'auto' : 'smooth') {
      const normalized = (nextIndex + slides.length) % slides.length;
      setActiveDot(normalized);
      viewport.scrollTo({ left: viewport.clientWidth * normalized, behavior });
    }

    function readIndexFromScroll() {
      if (!viewport.clientWidth) return;
      setActiveDot(Math.round(viewport.scrollLeft / viewport.clientWidth));
    }

    viewport.addEventListener(
      'scroll',
      () => {
        if (scrollFrame) return;
        scrollFrame = requestAnimationFrame(() => {
          scrollFrame = 0;
          readIndexFromScroll();
        });
      },
      { passive: true },
    );

    prevButton?.addEventListener('click', () => scrollToIndex(index - 1));
    nextButton?.addEventListener('click', () => scrollToIndex(index + 1));
    dots.forEach((dot, dotIndex) => {
      dot.addEventListener('click', () => scrollToIndex(dotIndex));
    });

    carousel.addEventListener('keydown', (event) => {
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        scrollToIndex(index - 1);
      } else if (event.key === 'ArrowRight') {
        event.preventDefault();
        scrollToIndex(index + 1);
      }
    });

    let resizeTimer = 0;
    window.addEventListener(
      'resize',
      () => {
        window.clearTimeout(resizeTimer);
        resizeTimer = window.setTimeout(() => {
          viewport.scrollTo({ left: viewport.clientWidth * index, behavior: 'auto' });
        }, 120);
      },
      { passive: true },
    );
  }
}

initTabs();
initServiceAccordion();
initCarousels();
