<script lang="ts">
	import { untrack } from 'svelte';
	import { page } from '$app/stores';
	import { goto, beforeNavigate } from '$app/navigation';
	import { getImage, archiveImage, getSequence, decidePossibleEdit } from '$lib/api';
	import {
		browsingContext,
		backDestination,
		backLabel,
		contextListing,
		groupsNearDuplicates
	} from '$lib/browsingContext';
	import { settingsStore } from '$lib/stores';
	import type {
		ImageDetail,
		ImageSummary,
		MetadataMode,
		OverlayMode,
		PossibleEditDecision
	} from '$lib/types';
	import { copyPath, hashNamed } from '$lib/imageCopies';
	import { ViewerWindow } from '$lib/viewerWindow.svelte';
	import { FileActions } from '$lib/fileActions.svelte';
	import { viewerIntent } from '$lib/viewerKeys';
	import { slideshowStore } from '$lib/slideshowStore.svelte';
	import { createSlidePreloader, neighborsToPreload } from '$lib/slidePreloader';
	import { attachSwipe } from '$lib/swipe';
	import { groupAround } from '$lib/review.svelte';
	import { isVideoFilename } from '$lib/media';
	import { readStored, writeStored } from '$lib/storage';
	import Icon from '$lib/components/Icon.svelte';
	import ImageViewer from '$lib/components/ImageViewer.svelte';
	import MetadataPanel from '$lib/components/MetadataPanel.svelte';
	import SlideshowOverlay from '$lib/components/SlideshowOverlay.svelte';
	import ConfirmDialog from '$lib/components/ConfirmDialog.svelte';
	import DeleteDialog from '$lib/components/DeleteDialog.svelte';
	import PossibleEditNotice from '$lib/components/PossibleEditNotice.svelte';

	let image = $state<ImageDetail | null>(null);
	// Bumped per load; a response for an earlier load is dropped, so the page
	// never shows an image the URL has already moved past.
	let loadSeq = 0;
	let error: string | null = $state(null);
	let pageEl: HTMLElement | null = $state(null);
	let bodyEl: HTMLElement | null = $state(null);
	let sheetHandleEl: HTMLElement | null = $state(null);

	let videoEl = $state<HTMLVideoElement | null>(null);
	let videoPlaying = $state(false);
	let videoMuted = $state(false);
	let bottomSheetOpen = $state(false);
	let topBarVisible = $state(false);
	let topBarTimer: ReturnType<typeof setTimeout> | null = null;
	let videoLoop = $state(readStored('video:loop', false));

	// Slides a slideshow keeps loaded ahead of and behind the one shown.
	const PRELOAD_AHEAD = 2;
	const PRELOAD_BEHIND = 2;

	const isVideo = $derived(image !== null && isVideoFilename(image.filename));

	$effect(() => { writeStored('video:loop', videoLoop); });

	const metadataModes: MetadataMode[] = ['hidden', 'compact', 'full'];
	const overlayModes: OverlayMode[] = ['none', 'minimal', 'full'];

	const ctx = $derived($browsingContext);
	const back = $derived(backDestination(ctx));
	const backText = $derived(backLabel(ctx));
	const browsedCollection = $derived(ctx?.type === 'collection' ? ctx.collectionId : undefined);
	const inSlideshow = $derived(slideshowStore.status !== 'idle');

	// The browsing context's listing around the current image, as prev/next walks it.
	const viewer = new ViewerWindow(async () => {
		await settingsStore.loaded;
		return ctx ? contextListing(ctx, $settingsStore.show_nsfw) : null;
	});
	// The delete and rename confirmations, pinned to the image they were asked for.
	const actions = new FileActions();

	function showTopBar() {
		topBarVisible = true;
		if (topBarTimer) clearTimeout(topBarTimer);
		topBarTimer = setTimeout(() => (topBarVisible = false), 3000);
	}

	function handleTap() {
		if (bottomSheetOpen) {
			bottomSheetOpen = false;
			return;
		}
		showTopBar();
	}

	async function load(hash: string) {
		const seq = ++loadSeq;
		error = null;
		try {
			const loaded = await getImage(hash);
			if (seq !== loadSeq) return;
			image = loaded;
			if (viewer.show(hash)) {
				// A slideshow walks its own listing; the window waits for it to end.
				if (!inSlideshow && !viewer.covers(viewer.currentIndex)) void refreshWindow(loaded);
			} else if (inSlideshow) {
				viewer.currentIndex = -1;
			} else {
				await refreshWindow(loaded, true);
			}
		} catch (e) {
			if (seq !== loadSeq) return;
			error = e instanceof Error ? e.message : 'Failed to load image';
			image = null;
		}
	}

	/** Fetch the window around `around`, and start a slideshow that was waiting
	 * for one. */
	async function refreshWindow(around: ImageSummary, force = false) {
		const shown = $page.params.hash ?? around.content_hash;
		const applied = await viewer.refresh(around, shown, force);
		if (applied && slideshowStore.consumePendingStart()) {
			enterSlideshow();
		}
	}

	function navigate(delta: number) {
		// In a slideshow, ←/→ walk the slideshow's own order, sorted or
		// shuffled (matching auto-advance), instead of the viewer's window.
		if (inSlideshow) {
			slideshowStore.resetTimer();
			if (delta < 0) slideshowStore.back();
			else slideshowStore.advance();
			return;
		}
		const target = viewer.step(delta);
		if (target) goto(`/image/${target.content_hash}`);
	}

	// The slideshow walks the whole listing the viewer was opened from, with
	// each image's ELO score when that listing is a collection.
	async function enterSlideshow() {
		if (!ctx || !image || viewer.neighbors.length === 0) return;
		const shown = image.content_hash;
		await settingsStore.loaded;
		const items = await getSequence(contextListing(ctx, $settingsStore.show_nsfw));
		if (items.length === 0) return;
		const idx = items.findIndex((i) => i.content_hash === shown);
		slideshowStore.enter(items, Math.max(idx, 0), (hash) => goto(`/image/${hash}`));
	}

	// Once a slideshow ends, fetch the window around the image it stopped on
	// if that image lies outside the current one.
	$effect(() => {
		if (inSlideshow) return;
		untrack(() => {
			if (image && viewer.currentIndex < 0) void refreshWindow(image, true);
		});
	});

	function toggleVideoPlayback() {
		const v = videoEl;
		if (!v) return;
		if (v.paused) v.play().catch(() => {});
		else v.pause();
	}

	function toggleVideoMute() {
		if (videoEl) videoEl.muted = !videoEl.muted;
	}

	// Mirror the video element's playback/mute state so the custom controls
	// (which replace the native chrome) can reflect and toggle it.
	$effect(() => {
		const v = videoEl;
		if (!v) return;
		const sync = () => {
			videoPlaying = !v.paused;
			videoMuted = v.muted;
		};
		sync();
		v.addEventListener('play', sync);
		v.addEventListener('pause', sync);
		v.addEventListener('volumechange', sync);
		return () => {
			v.removeEventListener('play', sync);
			v.removeEventListener('pause', sync);
			v.removeEventListener('volumechange', sync);
		};
	});

	// The near-duplicate group of the image shown, in a grid filtered to
	// them; empty otherwise.
	const reviewable = $derived(
		groupsNearDuplicates(ctx) && viewer.currentIndex >= 0
			? groupAround(viewer.neighbors, viewer.currentIndex)
			: []
	);

	function reviewGroup() {
		if (reviewable.length >= 2) goto(`/review?images=${reviewable.join(',')}&next`);
	}

	function onKeydown(e: KeyboardEvent) {
		const tag = (e.target as HTMLElement).tagName;
		if (tag === 'INPUT' || tag === 'TEXTAREA') return;
		const intent = viewerIntent(e.key, {
			inSlideshow,
			isVideo,
			busy: actions.busy,
			reviewable: reviewable.length >= 2
		});
		if (!intent) return;
		e.preventDefault();
		switch (intent) {
			case 'prev':
				navigate(-1);
				break;
			case 'next':
				navigate(1);
				break;
			case 'back':
				goto(back);
				break;
			case 'exit-slideshow':
				slideshowStore.exit();
				break;
			case 'toggle-info':
				if (inSlideshow) {
					const idx = overlayModes.indexOf(slideshowStore.overlayMode);
					slideshowStore.setOverlayMode(overlayModes[(idx + 1) % overlayModes.length]);
				} else {
					const idx = metadataModes.indexOf(slideshowStore.metadataMode);
					slideshowStore.setMetadataMode(metadataModes[(idx + 1) % metadataModes.length]);
				}
				break;
			case 'toggle-play':
				slideshowStore.togglePlay();
				break;
			case 'start-slideshow':
				enterSlideshow();
				break;
			case 'toggle-fullscreen':
				if (pageEl) slideshowStore.toggleFullscreen(pageEl);
				break;
			case 'toggle-shuffle':
				slideshowStore.toggleShuffle();
				break;
			case 'toggle-weighted':
				slideshowStore.toggleWeighted();
				break;
			case 'toggle-video':
				toggleVideoPlayback();
				break;
			case 'review-group':
				reviewGroup();
				break;
		}
	}

	beforeNavigate(({ to }) => {
		if (!to?.url.pathname.startsWith('/image/')) {
			slideshowStore.exit();
		}
	});

	$effect(() => {
		const hash = $page.params.hash;
		if (hash) load(hash);
	});

	$effect(() => {
		const handler = () => {
			slideshowStore.setIsFullscreen(!!document.fullscreenElement);
		};
		document.addEventListener('fullscreenchange', handler);
		return () => document.removeEventListener('fullscreenchange', handler);
	});

	// Swipe navigation on the viewer body (non-slideshow)
	$effect(() => {
		if (!bodyEl || inSlideshow) return;
		return attachSwipe(bodyEl, {
			onSwipeLeft: () => navigate(1),
			onSwipeRight: () => navigate(-1),
			onTap: handleTap
		});
	});

	// Slideshow video playback: autoplay once, advance when it ends.
	$effect(() => {
		const v = videoEl;
		// Re-run on each slide so a new video autoplays.
		const _hash = image?.content_hash;
		if (!inSlideshow || !isVideo || !v) return;

		const onEnded = () => {
			if (slideshowStore.status === 'playing') slideshowStore.advance();
		};
		v.addEventListener('ended', onEnded);

		if (untrack(() => slideshowStore.status) === 'playing') {
			v.play().catch(() => {});
		}

		return () => v.removeEventListener('ended', onEnded);
	});

	// Slideshow timer vs. video: hold the timer while a video plays; on image
	// slides keep the interval running.
	$effect(() => {
		if (!inSlideshow) return;
		const playing = slideshowStore.status === 'playing';
		const _hash = image?.content_hash;
		if (!playing) return;
		if (isVideo) {
			if (videoEl?.ended) {
				// Resumed after the video finished while paused — move on.
				slideshowStore.advance();
			} else {
				slideshowStore.suspendTimer();
			}
		} else {
			slideshowStore.resetTimer();
		}
	});

	// Preload nearby images so manual navigation is instant. Videos are
	// skipped — their full files are too large to prefetch eagerly.
	let shownHash = $state<string | null>(null);
	const preloadNeighbors = createSlidePreloader();
	$effect(() => {
		if (inSlideshow) {
			preloadNeighbors([]);
			return;
		}
		const index = viewer.currentIndex;
		const shownLoaded = shownHash !== null && shownHash === viewer.neighbors[index]?.content_hash;
		preloadNeighbors(neighborsToPreload(viewer.neighbors, index, shownLoaded));
	});

	// In a slideshow, keep the slides around the one shown loaded instead.
	const preloadSlides = createSlidePreloader();
	$effect(() => {
		// Re-run on each slide and on a change of shuffle mode.
		const _hash = image?.content_hash;
		const _mode = slideshowStore.config.mode;
		if (!inSlideshow) {
			preloadSlides([]);
			return;
		}
		untrack(() =>
			preloadSlides([
				...slideshowStore.upcoming(PRELOAD_AHEAD),
				...slideshowStore.recent(PRELOAD_BEHIND)
			])
		);
	});

	// Swipe-down to close bottom sheet
	$effect(() => {
		if (!sheetHandleEl || !bottomSheetOpen) return;
		return attachSwipe(sheetHandleEl, { onSwipeDown: () => (bottomSheetOpen = false) }, { threshold: 40 });
	});

	// Cleanup top-bar timer on unmount
	$effect(() => () => {
		if (topBarTimer) clearTimeout(topBarTimer);
	});

	async function toggleArchive() {
		if (!image) return;
		const newState = !image.archived;
		image = await archiveImage(image.content_hash, newState);
		if (newState) leaveImage();
	}

	async function decideEdit(decision: PossibleEditDecision) {
		if (!image) return;
		image = await decidePossibleEdit(image.content_hash, decision);
		if (ctx?.filters?.possible_edits) leaveImage();
	}

	// Navigate away from an image the listing no longer includes, and drop
	// the window it was part of.
	function leaveImage() {
		const next = viewer.neighbors[viewer.currentIndex + 1] ?? viewer.neighbors[viewer.currentIndex - 1];
		viewer.clear();
		if (next) {
			goto(`/image/${next.content_hash}`);
		} else {
			goto(back);
		}
	}

	async function askDelete() {
		if (image) await actions.askDelete(image.content_hash);
	}

	async function askRename() {
		if (image) await actions.askRename(image.content_hash);
	}

	async function confirmRename() {
		const renamed = await actions.confirmRename();
		if (renamed && image?.content_hash === renamed) image = await getImage(renamed);
	}

	async function confirmDelete() {
		if (await actions.confirmDelete()) leaveImage();
	}
</script>

<svelte:window onkeydown={onKeydown} />

{#if error}
	<div class="error">{error}</div>
{:else if image}
	{#if inSlideshow}
		<div class="image-page" bind:this={pageEl}>
			<ImageViewer
				hash={image.content_hash}
				filename={image.filename}
				animated={image.animated}
				loop={false}
				bind:videoEl
			/>
			<SlideshowOverlay
				{image}
				currentIndex={slideshowStore.position}
				total={slideshowStore.total}
				status={slideshowStore.status}
				config={slideshowStore.config}
				isFullscreen={slideshowStore.isFullscreen}
				{isVideo}
				{videoPlaying}
				{videoMuted}
				eloAvailable={slideshowStore.eloAvailable}
				overlayMode={slideshowStore.overlayMode}
				onPrev={() => navigate(-1)}
				onNext={() => navigate(1)}
				onExit={() => slideshowStore.exit()}
				onTogglePlay={() => slideshowStore.togglePlay()}
				onToggleVideo={toggleVideoPlayback}
				onToggleMute={toggleVideoMute}
				onToggleShuffle={() => slideshowStore.toggleShuffle()}
				onToggleWeighted={() => slideshowStore.toggleWeighted()}
				onToggleFullscreen={() => pageEl && slideshowStore.toggleFullscreen(pageEl)}
				onOverlayModeChange={(m) => slideshowStore.setOverlayMode(m)}
			/>
		</div>
	{:else}
		<div class="image-page" bind:this={pageEl}>
			<div class="top-bar" class:visible={topBarVisible}>
				<a href={back}>{backText}</a>
				<span class="filename" title={image.filename}>{image.filename}</span>
				<div class="nav-buttons">
					<button class="control" disabled={viewer.currentIndex <= 0} onclick={() => navigate(-1)}>← Prev</button>
					<span class="position">
						{#if viewer.currentIndex >= 0}
							{viewer.position + 1} / {viewer.total}
						{/if}
					</span>
					<button
						class="control"
						disabled={viewer.currentIndex < 0 || viewer.currentIndex >= viewer.neighbors.length - 1}
						onclick={() => navigate(1)}
					>
						Next →
					</button>
					<button
						class="control"
						onclick={enterSlideshow}
						title="Start slideshow (Space)"
						disabled={viewer.neighbors.length === 0}
					>
						Slideshow
					</button>
					{#if isVideo}
						<button
							class="control loop-btn"
							class:active={videoLoop}
							onclick={() => (videoLoop = !videoLoop)}
							title="Toggle loop"
						>⟲ Loop</button>
					{/if}
					<button
						class="control archive-btn"
						class:archived={image.archived}
						onclick={toggleArchive}
						title={image.archived ? 'Unarchive' : 'Archive'}
					>{image.archived ? '↩ Unarchive' : '⬜ Archive'}</button>
					{#if reviewable.length >= 2}
						<button class="control" onclick={reviewGroup} title="Review this image's near-duplicate group (R)">
							Review group
						</button>
					{/if}
					<button class="control" onclick={askRename} title="Rename the image's files to its picture hash">
						Rename…
					</button>
					<button class="control" onclick={askDelete} title="Delete the image's files from disk">
						Delete…
					</button>
				</div>
				<!-- Mobile-only: counter + action buttons -->
				<span class="mobile-counter">
					{#if viewer.currentIndex >= 0}{viewer.position + 1} / {viewer.total}{/if}
				</span>
				<div class="mobile-actions">
					{#if isVideo}
						<button
							class="mobile-btn"
							class:active={videoLoop}
							onclick={() => (videoLoop = !videoLoop)}
							title="Toggle loop"
						>
							<Icon name="loop" />
							<span class="mobile-btn-label">Loop</span>
						</button>
					{:else}
						<button
							class="mobile-btn"
							onclick={enterSlideshow}
							disabled={viewer.neighbors.length === 0}
							title="Start slideshow"
						>
							<Icon name="play" />
							<span class="mobile-btn-label">Slides</span>
						</button>
					{/if}
					<button
						class="mobile-btn"
						class:active={image.archived}
						onclick={toggleArchive}
						title={image.archived ? 'Unarchive' : 'Archive'}
					>
						<Icon name={image.archived ? 'unarchive' : 'archive'} />
						<span class="mobile-btn-label">{image.archived ? 'Restore' : 'Archive'}</span>
					</button>
					<button class="mobile-btn" onclick={askDelete} title="Delete the image's files from disk">
						<Icon name="trash" />
						<span class="mobile-btn-label">Delete</span>
					</button>
					<button class="mobile-btn" onclick={() => { bottomSheetOpen = true; showTopBar(); }} title="Image info">
						<Icon name="info" />
						<span class="mobile-btn-label">Info</span>
					</button>
				</div>
			</div>

			<!-- body: desktop flex row; mobile full-screen -->
			<!-- svelte-ignore a11y_no_static_element_interactions -->
			<div class="body" bind:this={bodyEl} style="touch-action: none">
				<ImageViewer
					hash={image.content_hash}
					filename={image.filename}
					animated={image.animated}
					loop={videoLoop}
					bind:videoEl
					onloaded={(hash) => (shownHash = hash)}
				/>
				<!-- Desktop: metadata side panel. Hidden on mobile via CSS. -->
				<div class="metadata-side">
					<MetadataPanel {image} collectionId={browsedCollection} mode={slideshowStore.metadataMode} />
				</div>
			</div>

			{#if image.possible_edit}
				<PossibleEditNotice edit={image.possible_edit} ondecide={decideEdit} />
			{/if}

			<!-- Video playback controls, bottom-centered -->
			{#if isVideo}
				<div class="video-controls" class:visible={topBarVisible}>
					<button class="mobile-btn" onclick={toggleVideoPlayback} title="Play/pause video (k)">
						<Icon name={videoPlaying ? 'pause' : 'play'} />
					</button>
					<button
						class="mobile-btn"
						class:active={videoMuted}
						onclick={toggleVideoMute}
						title="Mute/unmute video"
					>
						<Icon name={videoMuted ? 'mute' : 'volume'} />
					</button>
				</div>
			{/if}

			<!-- Mobile bottom sheet -->
			{#if bottomSheetOpen}
				<button class="sheet-backdrop" onclick={() => (bottomSheetOpen = false)} aria-label="Close metadata"></button>
				<div class="bottom-sheet">
					<div class="sheet-handle-area" bind:this={sheetHandleEl}>
						<div class="sheet-handle"></div>
					</div>
					<MetadataPanel {image} collectionId={browsedCollection} mode="full" />
				</div>
			{/if}
		</div>
	{/if}
{:else}
	<div class="loading">Loading…</div>
{/if}

{#if actions.deleting}
	<DeleteDialog
		images={1}
		copies={actions.deleting.copies}
		message={actions.deleting.message}
		onconfirm={confirmDelete}
		oncancel={() => actions.cancelDelete()}
	/>
{/if}

{#if actions.renaming}
	<ConfirmDialog
		open
		title="Rename this image's files to its hash?"
		confirmLabel="Rename {actions.renaming.copies.length} {actions.renaming.copies.length === 1
			? 'file'
			: 'files'}"
		canConfirm={actions.renaming.copies.length > 0 && actions.renamingReadOnly.length === 0}
		onconfirm={confirmRename}
		oncancel={() => actions.cancelRename()}
	>
		{#if actions.renaming.message}
			<p class="confirm-message">{actions.renaming.message}</p>
		{/if}
		{#if actions.renamingReadOnly.length > 0}
			<p>
				Some copies are in sources Thalimage may not change. To rename the image's files, mark
				{actions.renamingReadOnly.length === 1 ? 'this source' : 'these sources'} writable in Settings
				first:
			</p>
			<ul class="file-list">
				{#each actions.renamingReadOnly as folder (folder)}
					<li>{folder}</li>
				{/each}
			</ul>
		{:else if actions.renaming.copies.length > 0}
			<p>
				Each copy below takes the picture hash as its name, in the same folder and with the same
				extension, and its sidecars follow. A copy whose folder already holds the image under that
				name is deleted instead; its metadata stays with the image. The original names are kept.
			</p>
		{/if}
		<ul class="file-list">
			{#each actions.renaming.copies as copy (copyPath(copy))}
				<li>
					{copyPath(copy)}
					<div class="file-note">→ {hashNamed(copy, actions.renaming.hash).relative_path}</div>
				</li>
			{/each}
		</ul>
	</ConfirmDialog>
{/if}

<style>
	.image-page {
		display: flex;
		flex-direction: column;
		height: 100%;
		position: relative;
	}

	.top-bar {
		display: flex;
		align-items: center;
		justify-content: space-between;
		padding: 8px 16px;
		background: #1a1a1a;
		border-bottom: 1px solid #333;
		flex-shrink: 0;
	}

	/* Long names truncate so the buttons stay on screen */
	.filename {
		flex: 1 1 auto;
		min-width: 0;
		margin: 0 12px;
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
		text-align: center;
		color: #ccc;
		font-size: 0.9rem;
	}

	.nav-buttons {
		display: flex;
		flex-shrink: 0;
		align-items: center;
		gap: 8px;
	}

	.loop-btn.active {
		border-color: #6ea8fe;
		color: #6ea8fe;
	}

	.confirm-message {
		color: #f88;
	}

	.file-note {
		color: #888;
	}

	.file-list {
		margin: 8px 0;
		padding-left: 18px;
		font-family: monospace;
		font-size: 0.8rem;
	}

	.archive-btn.archived {
		border-color: #f6a84b;
		color: #f6a84b;
	}

	.position {
		color: #888;
		font-size: 0.85rem;
		min-width: 60px;
		text-align: center;
	}

	.body {
		flex: 1;
		display: flex;
		min-height: 0;
	}

	/* metadata-side passes display through to the panel */
	.metadata-side {
		display: contents;
	}

	/* Mobile-only elements hidden on desktop */
	.mobile-counter {
		display: none;
	}

	.mobile-actions {
		display: none;
	}

	.error {
		padding: 32px;
		text-align: center;
		color: #f66;
	}

	.loading {
		padding: 32px;
		text-align: center;
		color: #888;
	}

	/* Video playback controls, bottom-centered. Always shown on desktop; on
	   mobile they fade with the rest of the chrome (see media query). */
	.video-controls {
		position: absolute;
		left: 0;
		right: 0;
		bottom: 0;
		z-index: 10;
		display: flex;
		justify-content: center;
		gap: 8px;
		padding: 16px 16px calc(16px + env(safe-area-inset-bottom));
	}

	.video-controls .mobile-btn {
		display: flex;
		align-items: center;
		justify-content: center;
		background: rgba(255, 255, 255, 0.15);
		border: 1px solid rgba(255, 255, 255, 0.3);
		border-radius: 4px;
		color: #fff;
		cursor: pointer;
		font-size: 1rem;
		padding: 8px 14px;
		min-height: 44px;
		min-width: 44px;
	}

	.video-controls .mobile-btn.active {
		border-color: #6ea8fe;
		color: #6ea8fe;
	}

	@media (max-width: 768px) {
		/* top-bar becomes a transparent overlay that fades in on tap */
		.top-bar {
			position: absolute;
			top: 0;
			left: 0;
			right: 0;
			z-index: 10;
			opacity: 0;
			pointer-events: none;
			padding: calc(8px + env(safe-area-inset-top)) max(16px, env(safe-area-inset-right))
				8px max(16px, env(safe-area-inset-left));
			background: linear-gradient(rgba(0, 0, 0, 0.7), transparent);
			border-bottom: none;
			transition: opacity 0.4s;
		}

		.top-bar.visible {
			opacity: 1;
			pointer-events: auto;
		}

		/* Bottom video controls fade with the top bar on mobile */
		.video-controls {
			opacity: 0;
			pointer-events: none;
			background: linear-gradient(transparent, rgba(0, 0, 0, 0.7));
			transition: opacity 0.4s;
		}

		.video-controls.visible {
			opacity: 1;
			pointer-events: auto;
		}

		/* Hide desktop controls and filename on mobile */
		.nav-buttons {
			display: none;
		}

		.filename {
			display: none;
		}

		/* Show mobile-only elements */
		.mobile-counter {
			display: block;
			color: #ddd;
			font-size: 0.85rem;
		}

		.mobile-actions {
			display: flex;
			gap: 8px;
		}

		.mobile-btn {
			display: flex;
			flex-direction: column;
			align-items: center;
			justify-content: center;
			gap: 3px;
			background: rgba(255, 255, 255, 0.15);
			border: 1px solid rgba(255, 255, 255, 0.3);
			border-radius: 4px;
			color: #fff;
			cursor: pointer;
			padding: 4px 8px;
			min-height: 44px;
			min-width: 44px;
		}

		.mobile-btn-label {
			font-size: 10px;
			line-height: 1;
			letter-spacing: 0.01em;
		}

		.mobile-btn:disabled {
			opacity: 0.4;
		}

		.mobile-btn.active {
			border-color: #6ea8fe;
			color: #6ea8fe;
		}

		/* body fills the full image-page area */
		.body {
			position: absolute;
			inset: 0;
		}

		/* hide desktop side panel */
		.metadata-side {
			display: none;
		}

		/* bottom sheet backdrop */
		.sheet-backdrop {
			position: fixed;
			inset: 0;
			background: rgba(0, 0, 0, 0.4);
			z-index: 50;
		}

		/* bottom sheet */
		.bottom-sheet {
			position: fixed;
			left: 0;
			right: 0;
			bottom: 0;
			height: 60%;
			padding-bottom: env(safe-area-inset-bottom);
			background: #1a1a1a;
			border-top: 1px solid #444;
			border-radius: 16px 16px 0 0;
			z-index: 60;
			display: flex;
			flex-direction: column;
			overflow: hidden;
			animation: sheet-up 0.25s ease;
		}

		@keyframes sheet-up {
			from {
				transform: translateY(100%);
			}
			to {
				transform: translateY(0);
			}
		}

		.sheet-handle-area {
			padding: 12px 0 8px;
			flex-shrink: 0;
			touch-action: none;
			cursor: grab;
		}

		.sheet-handle {
			width: 40px;
			height: 4px;
			background: #555;
			border-radius: 2px;
			margin: 0 auto;
		}
	}
</style>
