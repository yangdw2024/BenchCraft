import '@testing-library/jest-dom';

if (typeof window !== 'undefined') {
  window.scrollTo = () => undefined;
}
if (typeof window !== 'undefined' && !window.ResizeObserver) {
  window.ResizeObserver = class ResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  };
}
