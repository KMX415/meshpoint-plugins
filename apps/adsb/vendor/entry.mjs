// Entry for frontend/adsb_map3d_vendor.js. Exposes exactly what the 3D map uses on
// window.AdsbMap3d.vendor, so the bundle only carries the three.js classes it needs.
import {
    AdditiveBlending, BoxGeometry, BufferAttribute, BufferGeometry, ClampToEdgeWrapping, Color, CylinderGeometry,
    DoubleSide, DynamicDrawUsage, EdgesGeometry, ExtrudeGeometry, Group, HalfFloatType, LatheGeometry, Line,
    LineBasicMaterial, LineLoop, LineSegments, LinearToneMapping, MathUtils, Mesh, MeshBasicMaterial, NoColorSpace,
    PerspectiveCamera, Points, PointsMaterial, RingGeometry, Scene, ShaderMaterial, Shape, SphereGeometry, Texture,
    Vector2, Vector3, Vector4, WebGLRenderTarget, WebGLRenderer,
} from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { EffectComposer } from 'three/examples/jsm/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/examples/jsm/postprocessing/RenderPass.js';
import { UnrealBloomPass } from 'three/examples/jsm/postprocessing/UnrealBloomPass.js';
import { OutputPass } from 'three/examples/jsm/postprocessing/OutputPass.js';
import { ShaderPass } from 'three/examples/jsm/postprocessing/ShaderPass.js';
import { SMAAPass } from 'three/examples/jsm/postprocessing/SMAAPass.js';
import { CSS2DRenderer, CSS2DObject } from 'three/examples/jsm/renderers/CSS2DRenderer.js';
import { mergeGeometries } from 'three/examples/jsm/utils/BufferGeometryUtils.js';
import { VectorTile } from '@mapbox/vector-tile';
import Pbf from 'pbf';

const THREE = {
    AdditiveBlending, BoxGeometry, BufferAttribute, BufferGeometry, ClampToEdgeWrapping, Color, CylinderGeometry,
    DoubleSide, DynamicDrawUsage, EdgesGeometry, ExtrudeGeometry, Group, HalfFloatType, LatheGeometry, Line,
    LineBasicMaterial, LineLoop, LineSegments, LinearToneMapping, MathUtils, Mesh, MeshBasicMaterial, NoColorSpace,
    PerspectiveCamera, Points, PointsMaterial, RingGeometry, Scene, ShaderMaterial, Shape, SphereGeometry, Texture,
    Vector2, Vector3, Vector4, WebGLRenderTarget, WebGLRenderer,
};

const NS = (window.AdsbMap3d = window.AdsbMap3d || {});
NS.vendor = {
    THREE, OrbitControls, EffectComposer, RenderPass, UnrealBloomPass, OutputPass, ShaderPass, SMAAPass,
    CSS2DRenderer, CSS2DObject, mergeGeometries, mvt: { VectorTile, Pbf },
};
