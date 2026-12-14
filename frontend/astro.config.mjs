// @ts-check
import { defineConfig } from 'astro/config';
import node from '@astrojs/node';

// https://astro.build/config
export default defineConfig({
  output: 'server',
  compressHTML: true,
  security: {
    checkOrigin: false,
  },
  server: {
    port: 7330,
  },
  adapter: node({
    mode: 'standalone'
  })
});
