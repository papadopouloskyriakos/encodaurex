#pragma once
#include <string>
namespace ea::model {
inline std::string probe_preamble() {
  return R"CPP(#include <array>
#include <cstdint>
#include <cerrno>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <vector>
#include <fcntl.h>
#include <unistd.h>
#include "tim/vx/context.h"
#include "tim/vx/graph.h"
#include "tim/vx/tensor.h"
#include "tim/vx/ops/nbg.h"
#include "tim/vx/ops/activations.h"
#include "tim/vx/ops/conv2d.h"
#include "tim/vx/ops/deconv.h"
#include "tim/vx/ops/reduce.h"
#include "tim/vx/ops/pad.h"
#include "tim/vx/ops/slice.h"
#include "tim/vx/ops/elementwise.h"
#include "tim/vx/ops/simple_operations.h"
#include "tim/vx/ops/reshape.h"
#include "tim/vx/ops/instancenormalization.h"
#include "tim/vx/ops/transpose.h"
using namespace tim::vx;
void need(bool ok,const char *message){if(!ok)throw std::runtime_error(message);}
std::vector<char> read_file(const char *path,size_t count){std::ifstream file(path,std::ios::binary);std::vector<char> data(count);need(bool(file.read(data.data(),count))&&file.peek()==EOF,"wrong input size");return data;}
void save(const char *path,const std::vector<char> &data){int fd=open(path,O_WRONLY|O_CREAT|O_EXCL,0600);need(fd>=0,"output already exists or cannot be created");size_t offset=0;while(offset<data.size()){auto count=write(fd,data.data()+offset,data.size()-offset);if(count<0&&errno==EINTR)continue;if(count<=0)break;offset+=count;}bool ok=offset==data.size()&&!fsync(fd);if(close(fd))ok=false;if(!ok){unlink(path);throw std::runtime_error("output write failed");}}
void check_header(const std::vector<char>&data){need(data.size()>=12&&std::string(data.data(),4)=="VPMN","invalid NBG header");uint32_t target=0;for(int index=0;index<4;++index)target|=uint32_t(uint8_t(data[8+index]))<<(8*index);need(target==0x1000003b,"NBG target mismatch");}
)CPP";
}
inline std::string probe_begin() {
  return R"CPP(int main(int argc,char **argv){try{need(argc%2==1,"supply input/output pairs");auto context=Context::Create();need(bool(context),"no vendor context");auto graph=context->CreateGraph();need(bool(graph),"no vendor graph");
)CPP";
}
inline std::string probe_norm() {
  return R"CPP(#include "builtin_op_impl.h"
#include "vsi_nn_pub.h"
namespace tim { namespace vx { namespace ops {
class EAGroupNorm : public BuiltinOp {
 float epsilon_;
public:
 EAGroupNorm(Graph *graph,float epsilon):BuiltinOp(graph,VSI_NN_OP_GROUP_NORM,3,1,DataLayout::WHCN),epsilon_(epsilon){impl()->node()->nn_param.groupnorm.eps=epsilon;impl()->node()->nn_param.groupnorm.group_num=1;}
 std::shared_ptr<Operation> Clone(std::shared_ptr<Graph>&graph)const override{return graph->CreateOperation<EAGroupNorm>(epsilon_);}
};}}}
)CPP";
}
inline std::string probe_compile() {
  return R"CPP(size_t size=0;need(graph->CompileToBinary(nullptr,&size)&&size>=12&&size<=100000000,"vendor compile failed");std::vector<char> binary(size);need(graph->CompileToBinary(binary.data(),&size)&&size<=binary.size(),"vendor export failed");binary.resize(size);check_header(binary);save("candidate.nb",binary);std::cout<<"NBG_TARGET 0x1000003b\n";
)CPP";
}
inline std::string probe_replay() {
  return R"CPP(need(argc>=3,"supply at least one pair");std::vector<char> binary;char block[8192];while(std::cin.read(block,sizeof(block))||std::cin.gcount()){need(binary.size()+std::cin.gcount()<=100000000,"NBG too large");binary.insert(binary.end(),block,block+std::cin.gcount());}need(std::cin.eof(),"cannot read NBG");check_header(binary);graph->CreateOperation<ops::NBG>(binary.data(),1,1)->BindInputs({input}).BindOutputs({output});need(graph->Compile(),"cannot load NBG");
)CPP";
}
inline std::string probe_run(size_t in, size_t out) {
  return "for(int index=1;index<argc;index+=2){auto "
         "data=read_file(argv[index]," +
         std::to_string(in) +
         ");need(input->CopyDataToTensor(data.data())&&graph->Run(),"
         "\"simulator run failed\");std::vector<char> result(" +
         std::to_string(out) +
         ");need(output->CopyDataFromTensor(result.data()),\"simulator output "
         "failed\");save(argv[index+1],result);}return 0;}catch(const "
         "std::exception& error){std::cerr<<error.what()<<'\\n';return 1;}}\n";
}
} // namespace ea::model
