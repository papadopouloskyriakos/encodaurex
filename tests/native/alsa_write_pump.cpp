#include "../../native/alsa_write_pump.hpp"
#include <cassert>
#include <deque>
#include <string>
#include <vector>

struct Fixture {
    double clock=0;
    std::deque<long> writes, waits, resumes;
    std::vector<size_t> accepted;
    std::vector<std::string> events;
    bool stopped=false, unplugged=false;
    int resets=0, drops=0;
    double seconds() const {return clock;}
    bool stopping() const {return stopped;}
    bool disconnected() const {return unplugged;}
    long pop(std::deque<long>& q, long fallback) {
        if(q.empty()) return fallback;
        auto n=q.front();q.pop_front();return n;
    }
    long write(size_t offset,size_t n) {clock+=.005;assert(offset==accepted.size());return pop(writes,n);}
    long wait(int ms) {clock+=ms/1000.;return pop(waits,1);}
    long resume() {return pop(resumes,0);}
    void pause(){clock+=.01;}
    void event(const char *s,size_t){events.emplace_back(s);}
    int drop(){++drops;return 0;}
    int prepare(){++resets;return 0;}
    [[noreturn]] void fail(const char*,long rc){throw rc;}
    void check(const char*s,int rc){if(rc<0)fail(s,rc);}
    void run(long expected=0){
        long outcome=0;
        try {
            ea::playback::write_frames(*this,480,[&](size_t first,size_t n){
                for(size_t i=0;i<n;++i) accepted.push_back(first+i);
            });
        } catch(long e){outcome=e;}
        assert(outcome==expected);
        for(size_t i=0;i<accepted.size();++i) assert(accepted[i]==i);
        if(!outcome) assert(accepted.size()==480);
    }
};
int main(){
    Fixture a;a.writes={240,-EAGAIN,0,-EPIPE,-EINTR,120,-ESTRPIPE,120};
    a.waits={-EINTR,-EPIPE};a.resumes={-EAGAIN,0};a.run();assert(a.resets==2);
    Fixture b;b.writes={240};b.writes.insert(b.writes.end(),35,-EAGAIN);b.run();assert(b.drops==1);
    Fixture c;c.writes={240,-ENODEV};c.run(-ENODEV);assert(c.accepted.size()==240);
    Fixture d;d.writes.assign(300,0);d.run(-ETIMEDOUT);assert(d.resets==3 && d.accepted.empty());
    Fixture e;e.writes={-ESTRPIPE};e.resumes={-ENOSYS};e.run();assert(e.resets==1);
    Fixture f;f.stopped=true;f.run(-ECANCELED);assert(f.accepted.empty());
    Fixture g;g.writes={-EAGAIN};g.waits={-EBADFD};g.run(-EBADFD);
    Fixture h;h.writes.assign(250,-EINTR);h.unplugged=true;h.run(-ENODEV);assert(h.resets==0);
}
