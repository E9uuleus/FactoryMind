<template>
  <svg class="production-line" viewBox="0 0 466 268" fill="none" aria-hidden="true">
    <defs>
      <pattern id="grid" width="44" height="22" patternUnits="userSpaceOnUse">
        <path d="m0 0 44 22m0-22L0 22" stroke="#c9dafb" stroke-width=".8" />
      </pattern>
      <radialGradient id="fade">
        <stop offset=".52" stop-color="white"/><stop offset="1" stop-color="white" stop-opacity="0"/>
      </radialGradient>
      <mask id="floor"><ellipse cx="240" cy="154" rx="237" ry="115" fill="url(#fade)"/></mask>
      <linearGradient id="shell" x2="0.4" y2="1">
        <stop stop-color="#fff"/><stop offset="1" stop-color="#e4edff"/>
      </linearGradient>
      <linearGradient id="edge" x2="1" y2="0.3">
        <stop stop-color="#c8dbff"/><stop offset="1" stop-color="#99baf2"/>
      </linearGradient>
      <linearGradient id="enamel" x2="0.65" y2="1">
        <stop stop-color="#609eff"/><stop offset=".48" stop-color="#3975f8"/><stop offset="1" stop-color="#1b4ecc"/>
      </linearGradient>
      <linearGradient id="window" x2="0.8" y2="1">
        <stop stop-color="#153b82"/><stop offset="1" stop-color="#507ce1"/>
      </linearGradient>
      <filter id="shadow" x="-30%" y="-40%" width="160%" height="200%">
        <feGaussianBlur stdDeviation="6"/>
      </filter>
      <g id="crate" stroke-linejoin="round" stroke-width="1">
        <path d="m0 0 22 11v21L0 21z" fill="#f0f6ff" stroke="#c2d6fc"/>
        <path d="m22 11 21-10v20L22 32z" fill="#adcafa" stroke="#9cbaf0"/>
        <path d="m0 0 21-10L43 1 22 11z" fill="white" stroke="#d5e3fd"/>
        <path d="m9-4 5-2.5 22 11v7l-5 2.5V7z" fill="#6a9aff"/>
        <path d="m4 15 9 4.5v5L4 20z" fill="#80a4e8"/>
      </g>
      <g id="leg">
        <path d="m0 0 9 4.5v24L0 24z" fill="url(#edge)"/>
        <path d="m9 4.5 7-3.5v24l-7 3.5z" fill="#7598d8"/>
        <path d="m-2 22 11 5.5 9-4.5v4l-9 4.5L-2 26z" fill="#4166af"/>
      </g>
      <g id="pivot" stroke-linejoin="round">
        <ellipse rx="13" ry="14" fill="#1545b2" stroke="#1444b3"/>
        <ellipse cx="-3" cy="-1" rx="12.5" ry="13.5" fill="#77adff" stroke="#2a67e7"/>
        <ellipse cx="-4" cy="-1.5" rx="10" ry="11" fill="url(#shell)" stroke="#eff6ff"/>
        <ellipse cx="-5" cy="-2" rx="6" ry="6.8" fill="#568eff"/>
        <ellipse cx="-5.5" cy="-2.3" rx="3" ry="3.6" fill="#c5dcff"/>
      </g>
    </defs>
    <path fill="url(#grid)" mask="url(#floor)" d="M0 0h466v268H0z"/>
    <g stroke="#8bb3ff" stroke-width="1.2" stroke-linecap="round">
      <path d="m63 163 54 27 23-11m225-5 48 24 18-9M228 91l18-9V41" stroke-dasharray="3 4"/>
      <path d="m40 135 18-9 27 13m283-89 19-10 29 15"/>
      <g fill="#fff" stroke-width="2">
        <circle cx="63" cy="163" r="3"/><circle cx="431" cy="189" r="3"/>
        <circle cx="246" cy="40" r="3"/><circle cx="416" cy="55" r="3"/>
      </g>
    </g>
    <path d="m66 141 235 116 132-66-12-11-72 35-202-101zM182 132l72 36 94 46 72-36-136-68z"
          filter="url(#shadow)" opacity=".28" fill="#6089e2"/>
    <!-- 加工中心 -->
    <g stroke-linejoin="round">
      <path d="m258 66 93 46v89l-93-46z" fill="url(#shell)" stroke="#bcd2fb"/>
      <path d="m351 112 61-31v89l-61 31z" fill="url(#edge)" stroke="#93b2ee"/>
      <path d="m258 66 61-31 93 46-61 31z" fill="#f6faff" stroke="#c1d7ff"/>
      <path d="m258 141 93 46v14l-93-46z" fill="#3868cb"/>
      <path d="m351 187 61-31v14l-61 31z" fill="#204797"/>
      <path d="m258 73 93 46v7l-93-46z" fill="#427fff"/>
      <path d="m351 119 61-31v7l-61 31z" fill="#2758c7"/>
      <path d="m266 89 54 27v50l-54-27z" fill="url(#edge)" stroke="#9cb7eb"/>
      <path d="m270 94 46 23v37l-46-23z" fill="url(#window)" stroke="#fff" stroke-width="2"/>
      <path d="m276 99 10 5 27 43-10-5zM293 108l6 3 16 25v5z" fill="#aaceff" opacity=".28"/>
      <path d="M293 104v50m-4-23v9m8-5v9" stroke="#eef6ff" stroke-width="2.4" stroke-linecap="round"/>
      <path d="m324 119 20 10v25l-20-10z" fill="#5882d6"/>
      <path d="m326 122 16 8v12l-16-8z" fill="#123879"/>
      <path d="m329 127 9 4.5m-9-1 6 3" stroke="#82dff6" stroke-width="1.4"/>
      <circle cx="328" cy="140" r="1.8" fill="#50e1b3"/><circle cx="334" cy="143" r="1.8" fill="white"/>
      <path d="m359 131 43-22v39l-43 22z" stroke="#89ace7"/>
      <path v-for="i in 4" :key="i" :d="`M367 ${131+i*5}l26-13`" stroke="#6b91d7" stroke-width="2.4"/>
      <path d="m295 66 30-15 31 15-30 15z" fill="#d7e6ff"/>
      <path v-for="i in 5" :key="i" :d="`M${297+i*4.9} ${65+i*2.4}l22-11`" stroke="#aac7fa" stroke-width="1.8"/>
      <path d="M368 85v-28" stroke="#5179be" stroke-width="5"/>
      <rect x="364" y="49" width="8" height="16" rx="3" fill="#184b99"/>
      <rect x="364" y="50" width="8" height="9" rx="3" fill="#27cbad"/>
      <ellipse cx="368" cy="50" rx="4" ry="2" fill="#77f0d8"/>
    </g>
    <!-- 机械臂和末端夹具 -->
    <g stroke-linecap="round" stroke-linejoin="round">
      <path d="m148 124 40-19 43 21v15l-39 20-44-22z" fill="#8faee8"/>
      <path d="m148 124 44 22v15l-44-22z" fill="#dbe8ff"/>
      <path d="m148 124 40-19 43 21-39 20z" fill="#f9fcff" stroke="#c9dcfb"/>
      <path d="M165 117v8c0 16 53 16 53 0v-8z" fill="#315ab6"/>
      <ellipse cx="191.5" cy="117" rx="26.5" ry="12" fill="#4a84fa"/>
      <path d="M171 103v13c0 12 41 12 41 0v-13z" fill="url(#enamel)"/>
      <ellipse cx="191.5" cy="103" rx="20.5" ry="9" fill="#87b8ff"/>
      <path d="M201 105q16-15 18-38T207 36" stroke="#274fa3" stroke-width="4"/>
      <path d="m182 94 9-59c3-18 28-18 26 2l-10 64q-3 15-17 11z" fill="#164abf" stroke="#1646b4" stroke-width="2"/>
      <path d="m174 94 12-60q3-15 17-12 11 3 9 15l-11 62z" fill="url(#enamel)" stroke="#3469d7"/>
      <path d="m181 91 11-55" stroke="#9bc3ff" stroke-width="4"/>
      <path d="m194 77 4-19" stroke="#1446bd" stroke-width="5"/>
      <use href="#pivot" transform="translate(190 98) scale(1.2)"/>
      <path d="M196 31Q177 1 114 48" stroke="#214595" stroke-width="3"/>
      <path d="m197 46-76 23q-17 5-18-10l5-11 79-27q18-6 21 6z" fill="#1b4dbd"/>
      <path d="m195 41-79 24q-11 4-14-7t8-14l78-26q12-3 16 8t-9 15z" fill="url(#enamel)" stroke="#3169e7"/>
      <path d="m118 47 66-22" stroke="#8fbbff" stroke-width="3.5"/>
      <path d="m139 49 28-9" stroke="#174cca" stroke-width="3"/>
      <use href="#pivot" transform="translate(202 32) scale(1.08)"/>
      <path d="M107 54v21l17 8V56" fill="#1c4eb6"/>
      <use href="#pivot" transform="translate(113 55) scale(.85)"/>
      <path d="M104 70v13l12 6 11-5V72z" fill="#7ea6ef"/>
      <path d="m104 70 12 6v13l-12-6z" fill="#e9f2ff"/>
      <path d="m105 83-9 6v10m25-12 8 6v10" stroke="#29487e" stroke-width="4"/>
    </g>
    <!-- 输送带 -->
    <use href="#leg" x="83" y="125"/><use href="#leg" x="189" y="178"/>
    <use href="#leg" x="300" y="233"/><use href="#leg" x="344" y="212"/>
    <path d="m70 110 245 122v13L70 123z" fill="#a4c2f6"/>
    <path d="m315 232 55-27v13l-55 27z" fill="#4875cb"/>
    <path d="m70 110 55-27 245 122-55 27z" fill="#eaf2ff" stroke="#83a8e7" stroke-linejoin="round"/>
    <path d="m77 110 48-23 238 118-48 23z" fill="#6080be"/>
    <path v-for="n in 24" :key="n" :d="`M${73+n*10} ${108+n*4.95}l45-22`"
          stroke="url(#shell)" stroke-width="4.5" stroke-linecap="round"/>
    <path d="m71 111 244 122" stroke="#f8fbff" stroke-width="3"/>
    <path d="m71 122 244 122" stroke="#628be0" stroke-width="2"/>
    <circle v-for="n in 12" :key="n" :cx="55+n*21" :cy="108+n*10.45" r="2" fill="#4672cb"/>
    <use href="#crate" x="133" y="99"/><use href="#crate" x="208" y="136"/>
    <use href="#crate" x="280" y="172"/>
  </svg>
</template>
