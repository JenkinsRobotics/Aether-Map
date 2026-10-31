// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { emptyShow } from '../document';
import { ShowPreview } from './ShowPreview';
afterEach(cleanup);

it('zooms the show preview out and back to fit, like the Mapping canvas', () => {
  vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
  const { container } = render(<ShowPreview show={emptyShow()} urls={{}} timeS={0} playing={false} />);
  const raster = () => (container.querySelector('.map-show-raster') as HTMLElement).style.transform;
  const fitted = raster();
  expect(screen.getByText('100%')).toBeTruthy();
  fireEvent.click(screen.getByRole('button', { name: 'Zoom out' }));
  expect(screen.getByText('80%')).toBeTruthy();
  expect(raster()).not.toBe(fitted);
  fireEvent.wheel(screen.getByLabelText('Show output preview'), { deltaY: -250 });
  expect(screen.queryByText('80%')).toBeNull();
  fireEvent.click(screen.getByRole('button', { name: 'Fit' }));
  expect(screen.getByText('100%')).toBeTruthy();
  expect(raster()).toBe(fitted);
});
