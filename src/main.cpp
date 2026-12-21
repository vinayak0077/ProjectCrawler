#include "crawler_engine.hpp"
#include <iostream>
#ifdef _WIN32
int wmain(int argc, wchar_t **argv)
#else
int main(int argc, char **argv)
#endif
{
  namespace fs = std::filesystem;
  try {
    auto root =
        fs::canonical(argc > 1 ? fs::path(argv[1]) : fs::current_path());
    auto name = root.filename();
    if (name.empty())
      name = "project";
    name += "_MAP.md";
    auto out = argc > 2 ? fs::path(argv[2]) : root / name;
    projectcrawler::generate(root, out);
    std::cout << "Wrote " << out << "\n";
  } catch (const std::exception &e) {
    std::cerr << e.what() << "\n";
    return 1;
  }
}
