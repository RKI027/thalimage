import { describe, expect, it } from 'vitest';
import { viewerIntent, type ViewerKeyState } from './viewerKeys';

const viewer: ViewerKeyState = {
	inSlideshow: false,
	isVideo: false,
	busy: false,
	reviewable: false
};
const slideshow = { ...viewer, inSlideshow: true };

describe('viewerIntent', () => {
	it('steps through the listing with the arrow keys', () => {
		expect(viewerIntent('ArrowLeft', viewer)).toBe('prev');
		expect(viewerIntent('ArrowRight', viewer)).toBe('next');
		expect(viewerIntent('ArrowRight', slideshow)).toBe('next');
	});

	it('goes back to the listing, or leaves the slideshow', () => {
		expect(viewerIntent('Escape', viewer)).toBe('back');
		expect(viewerIntent('Escape', slideshow)).toBe('exit-slideshow');
	});

	it('starts a slideshow, or pauses the one playing, with Space', () => {
		expect(viewerIntent(' ', viewer)).toBe('start-slideshow');
		expect(viewerIntent(' ', slideshow)).toBe('toggle-play');
	});

	it('cycles the metadata panel, or the slideshow overlay, with i', () => {
		expect(viewerIntent('i', viewer)).toBe('toggle-info');
		expect(viewerIntent('i', slideshow)).toBe('toggle-info');
	});

	it('keeps the slideshow’s own shortcuts inside it only', () => {
		expect(viewerIntent('f', slideshow)).toBe('toggle-fullscreen');
		expect(viewerIntent('s', slideshow)).toBe('toggle-shuffle');
		expect(viewerIntent('e', slideshow)).toBe('toggle-weighted');
		expect(viewerIntent('f', viewer)).toBeNull();
		expect(viewerIntent('s', viewer)).toBeNull();
		expect(viewerIntent('e', viewer)).toBeNull();
	});

	it('plays a video with k, wherever it is shown', () => {
		const video = { ...viewer, isVideo: true };
		expect(viewerIntent('k', video)).toBe('toggle-video');
		expect(viewerIntent('k', { ...video, inSlideshow: true })).toBe('toggle-video');
		expect(viewerIntent('k', viewer)).toBeNull();
	});

	it('reviews a near-duplicate group with r, outside a slideshow', () => {
		const grouped = { ...viewer, reviewable: true };
		expect(viewerIntent('r', grouped)).toBe('review-group');
		expect(viewerIntent('r', viewer)).toBeNull();
		expect(viewerIntent('r', { ...grouped, inSlideshow: true })).toBeNull();
	});

	it('leaves every key alone while a confirmation is open', () => {
		for (const key of ['ArrowLeft', 'ArrowRight', 'Escape', 'i', ' ', 'k', 'r']) {
			expect(viewerIntent(key, { ...viewer, isVideo: true, reviewable: true, busy: true })).toBeNull();
		}
		expect(viewerIntent('f', { ...slideshow, busy: true })).toBeNull();
	});

	it('has nothing to do for other keys', () => {
		expect(viewerIntent('q', viewer)).toBeNull();
		expect(viewerIntent('Enter', slideshow)).toBeNull();
	});
});
