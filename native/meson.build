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
core = static_library('vinyl-core', ['gesture.c', 'coalesce.c', 'json.c'],
  dependencies: [m_dep],
  gnu_symbol_visibility: 'hidden',
  pic: true,
)

trace = meson.project_source_root() / '..' / 'tests' / 'data' / 'touchpad-trace-elan.log'

gtk_dep = dependency('gtk+-3.0', version: '>=3.22.0')
gio_unix_dep = dependency('gio-unix-2.0')

# The Waybar module. Only wbcffi_* symbols are exported.
shared_library('vinyl_bar_waybar',
  ['module.c'],
  link_with: core,
  dependencies: [gtk_dep, gio_unix_dep, m_dep],
  name_prefix: '',
  gnu_symbol_visibility: 'hidden',
  install: true,
  install_dir: get_option('prefix') / 'lib' / 'vinyl-bar',
)

# A tiny stand-in for Waybar's CFFI loader. tests/test_native_module.py runs
# it under a Wayland compositor (not a meson test: it needs a display).
executable('vinyl-test-host', 'tests/test-host.c',
  dependencies: [gtk_dep, cc.find_library('dl', required: false)],
)

test('gesture',
  executable('test-gesture', 'tests/test-gesture.c', link_with: core, dependencies: [m_dep]),
  args: [trace],
)
test('json',
  executable('test-json', 'tests/test-json.c', link_with: core),
)
