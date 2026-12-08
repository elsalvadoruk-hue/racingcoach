import { runningClientAsset } from './clientAsset';

test('asset diagnostics carry only the running bundle filename', () => {
  expect(runningClientAsset()).toBeNull();
  const script = document.createElement('script');
  script.src = 'http://localhost:24157/static/js/main.1234abcd.js';
  document.body.appendChild(script);
  expect(runningClientAsset()).toBe('main.1234abcd.js');
  script.remove();
  expect(runningClientAsset()).toBe('main.1234abcd.js');
});
