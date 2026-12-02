<script lang="ts">
	// three.js for geometry the model produced: glTF/GLB, OBJ, STL, PLY.
	// Loaded on demand so a dashboard without a mesh panel does not pay for
	// the renderer.
	let { url, format = 'gltf', height = 260 }: {
		url: string | null;
		format?: 'gltf' | 'obj' | 'stl' | 'ply';
		height?: number;
	} = $props();

	let el: HTMLDivElement;
	let error = $state('');

	$effect(() => {
		const src = url;
		const fmt = format;
		if (!el || !src) return;
		let live = true;
		let stop: (() => void) | null = null;
		error = '';

		(async () => {
			try {
				const THREE = await import('three');
				const { OrbitControls } = await import('three/examples/jsm/controls/OrbitControls.js');

				let object: any;
				if (fmt === 'gltf') {
					const { GLTFLoader } = await import('three/examples/jsm/loaders/GLTFLoader.js');
					object = (await new GLTFLoader().loadAsync(src)).scene;
				} else if (fmt === 'obj') {
					const { OBJLoader } = await import('three/examples/jsm/loaders/OBJLoader.js');
					object = await new OBJLoader().loadAsync(src);
				} else {
					const Loader =
						fmt === 'stl'
							? (await import('three/examples/jsm/loaders/STLLoader.js')).STLLoader
							: (await import('three/examples/jsm/loaders/PLYLoader.js')).PLYLoader;
					const geometry = await new Loader().loadAsync(src);
					object = new THREE.Mesh(
						geometry as any,
						new THREE.MeshStandardMaterial({ color: 0x39a7dc, metalness: 0.15, roughness: 0.55 })
					);
				}
				if (!live) return;

				// OBJ carries no material, and the loader's default white does
				// not read against the dark card. glTF keeps its own materials.
				if (fmt === 'obj') {
					object.traverse((child: any) => {
						if (!child.isMesh) return;
						child.material = new THREE.MeshStandardMaterial({
							color: 0x39a7dc,
							metalness: 0.15,
							roughness: 0.55
						});
					});
				}

				const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
				renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
				renderer.setSize(el.clientWidth, el.clientHeight, false);
				renderer.domElement.style.width = '100%';
				renderer.domElement.style.height = '100%';
				renderer.domElement.style.display = 'block';
				el.appendChild(renderer.domElement);

				const scene = new THREE.Scene();
				scene.add(object);
				scene.add(new THREE.HemisphereLight(0xffffff, 0x30323a, 1.6));
				const key = new THREE.DirectionalLight(0xffffff, 2.0);
				key.position.set(1, 1.5, 2);
				scene.add(key);

				// Frame whatever the file contains, whatever its units. The bounding
				// sphere is what the camera has to clear, not the largest side.
				const box = new THREE.Box3().setFromObject(object);
				const center = box.getCenter(new THREE.Vector3());
				const sphere = box.getBoundingSphere(new THREE.Sphere());
				const radius = Math.max(sphere.radius, 1e-6);
				object.position.sub(center);

				const camera = new THREE.PerspectiveCamera(
					45,
					Math.max(el.clientWidth, 1) / Math.max(el.clientHeight, 1),
					radius / 100,
					radius * 100
				);
				const distance = (radius / Math.sin((camera.fov * Math.PI) / 360)) * 1.15;
				camera.position.set(distance * 0.7, distance * 0.5, distance);
				camera.lookAt(0, 0, 0);

				const controls = new OrbitControls(camera, renderer.domElement);
				controls.enableDamping = true;
				controls.dampingFactor = 0.08;

				const draw = () => {
					controls.update();
					renderer.render(scene, camera);
				};
				let raf = requestAnimationFrame(function loop() {
					raf = requestAnimationFrame(loop);
					draw();
				});

				const observer = new ResizeObserver(() => {
					const w = Math.max(el.clientWidth, 1);
					const h = Math.max(el.clientHeight, 1);
					renderer.setSize(w, h, false);
					camera.aspect = w / h;
					camera.updateProjectionMatrix();
				});
				observer.observe(el);

				stop = () => {
					cancelAnimationFrame(raf);
					observer.disconnect();
					controls.dispose();
					object.traverse?.((child: any) => {
						child.geometry?.dispose?.();
						const material = child.material;
						if (Array.isArray(material)) material.forEach((m) => m.dispose?.());
						else material?.dispose?.();
					});
					renderer.dispose();
					renderer.domElement.remove();
					if (live) error = '';
				};
			} catch (e) {
				if (live) error = e instanceof Error ? e.message : String(e);
			}
		})();

		return () => {
			live = false;
			stop?.();
			stop = null;
		};
	});
</script>

<div class="relative overflow-hidden rounded" style="height: {height}px">
	<div bind:this={el} class="h-full w-full"></div>
	{#if error}
		<p class="absolute inset-0 grid place-items-center bg-background/80 p-3 text-center text-xs text-destructive">
			Cannot load this mesh: {error}
		</p>
	{/if}
</div>