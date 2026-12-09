project(
  'vinyl-bar-waybar', 'c',
  version: '0.3.0',
  license: 'Unlicense',
  meson_version: '>=0.60.0',
  default_options: ['c_std=c11', 'warning_level=2', 'buildtype=debugoptimized'],
)

cc = meson.get_compiler('c')
add_project_arguments('-D_GNU_SOURCE', language: 'c')
m_dep = cc.find_library('m', required: false)

# Pure C units, no GTK: unit-tested on their own.
core = static_library('vinyl-core', ['gesture.c', 'json.c'],
  dependencies: [m_dep],
  pic: true,
)

trace = meson.project_source_root() / '..' / 'tests' / 'data' / 'touchpad-trace-elan.log'

test('gesture',
  executable('test-gesture', 'tests/test-gesture.c', link_with: core, dependencies: [m_dep]),
  args: [trace],
)
test('json',
  executable('test-json', 'tests/test-json.c', link_with: core),
)
