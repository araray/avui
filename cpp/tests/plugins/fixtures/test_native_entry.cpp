// Native test-plugin fixture: a real shared object exercising the
// controlled-discovery `EntryProvider` seam end to end. It carries no AVUI
// dependency — the entrypoint returns a static canonical JSON array holding
// one registry-entry document, and the loading test binds the module handle
// as the module keepalive (exact-build module retention; safe unload).
//
// Built manually (not CMake-registered):
//   g++ -std=c++17 -shared -fPIC fixtures/test_native_entry.cpp \
//     -o build-P3-scratch/libtest_native_entry.so
extern "C" const char *avui_plugin_test_entries_v1(void) {
  // One valid registry-entry document (dev-tool kind, trusted test origin).
  return "[{\"apiStability\":\"stable\",\"capabilities\":[],"
         "\"configSchema\":\"avui:empty\",\"factoryStatus\":\"in-process\","
         "\"framework\":\">=1.0.0 <2.0.0\",\"kind\":\"dev-tools\","
         "\"name\":\"devtool:org.avui.test.native\",\"origin\":{"
         "\"package\":\"org.avui.test.native\","
         "\"publisher\":\"AVUI Native Test Works\","
         "\"path\":\"/opt/avui-test/plugins\"},\"priority\":0,"
         "\"schema\":\"avui.registry-entry/v1\",\"status\":\"active\","
         "\"summary\":\"Native test plugin entry.\","
         "\"trustIsolation\":\"in-process-trusted\",\"version\":\"1.0.0\"}]";
}
