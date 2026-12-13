import { localTransportAge } from './localTransportAge';

test.each([
  [1000, 1000000, .001], [1000.00075, 1000000, .001],
  [999.99975, 1000000, .002], [999.502, 1000000, .499],
  [999.501, 1000000, .5], [0, 0, .001],
])('sender%s receiver%s has conservative upper age%s', (sender, receiver, expected) => {
  expect(localTransportAge(sender, receiver)).toBe(expected);
});

test('same-quantum send and receive ordering is deliberately unprovable', () => {
  const senderMs = 1000000.75, trueReceivedMs = 1000000.9;
  expect(senderMs).toBeLessThan(trueReceivedMs);
  expect(localTransportAge(senderMs / 1000, new Date(trueReceivedMs).valueOf())).toBe(.001);
  // Reversing true sub-ms order produces the same available integer observation.
  expect(localTransportAge(senderMs / 1000, 1000000)).toBe(.001);
});

test.each([
  [1000.001, 1000000], [1000.0016668, 1000000],
  [undefined, 1000000], [null, 1000000], ['1000', 1000000], [true, 1000000],
  [NaN, 1000000], [Infinity, 1000000], [-Infinity, 1000000], [-.001, 1000000],
  [Number.MAX_VALUE, 1000000], [(Number.MAX_SAFE_INTEGER + 2) / 1000, 1000000],
  [1000, undefined], [1000, null], [1000, '1000000'], [1000, true],
  [1000, NaN], [1000, Infinity], [1000, -1], [1000, 1000000.5],
  [1000, Number.MAX_SAFE_INTEGER + 1], [0, Number.MAX_SAFE_INTEGER],
])('unknown or invalid clock input %s / %s rejects', (sender, receiver) => {
  expect(localTransportAge(sender, receiver)).toBeNull();
});
