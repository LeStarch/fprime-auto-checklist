#include <fcntl.h>
#include <unistd.h>
typedef unsigned int U32;
class Drv {
  public:
    bool open(const char* path);
    void poll();
    int m_fd = -1;        // ok: stores the POSIX descriptor
    int m_count = 0;      // flagged: internal
    int m_copy = 0;       // flagged: copies an internal value
    int m_stat = 0;       // ok: stores ::read's result
    long m_wide = 0;      // flagged: widened copy of the descriptor
    short m_narrow = 0;   // flagged: narrowed copy of the descriptor
};
bool Drv::open(const char* path) {
    int fd = ::open(path, O_RDWR);   // ok
    if (fd < 0) { return false; }
    this->m_fd = fd;
    this->m_wide = fd;
    this->m_narrow = static_cast<short>(fd);
    static const int INVALID = -1;   // ok: sentinel compared with the descriptor
    if (fd == INVALID) { return false; }
    int n = 0;                       // flagged: a counter, though compared with the descriptor
    while (n < fd) { n++; }
    int total = n;                   // flagged: copy of the counter
    (void)total;
    int internal = 3;                // flagged
    this->m_copy = internal;
    long fuel = (path != nullptr) ? 1 : 2; // flagged
    (void)fuel;
    return true;
}
void Drv::poll() {
    unsigned char b = 0;             // ok: filled in by ::read
    int stat = 0;                    // ok: receives ::read's result
    stat = static_cast<int>(::read(this->m_fd, &b, 1));
    this->m_stat = stat;
    this->m_count++;
}
