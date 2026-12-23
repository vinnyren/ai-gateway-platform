// Generated from @vean/ui v0.51.5 packages/ui/src/resolver (the published
// CLI skips this step). Resolves S* components to the local copies in src/ui.
import { join } from 'node:path';
import { cwd } from 'node:process';
import type { ComponentResolver } from 'unplugin-vue-components';
import { keysOf, kebabCase, pascalCase } from '@vean/aria/shared';
import { components } from '../constants/components.ts';

function createResolver() {
  const map = new Map<string, string>();

  keysOf(components).forEach(key => {
    components[key].forEach(component => {
      map.set(component, key);
    });
  });

  const resolver: ComponentResolver = {
    type: 'component',
    resolve: (id: string) => {
      const name = pascalCase(id);

      const value = map.get(name);

      if (!value) {
        return null;
      }

      const path = kebabCase(value);

      return {
        name,
        from: join(cwd(), 'src/ui/components', path)
      };
    }
  };

  return resolver;
}

export default createResolver;
