typedef unsigned int U32;
typedef U32 FwOpcodeType;

namespace Fw {
enum CmdResponse { OK, EXECUTION_ERROR };
}

class Component {
  public:
    // Violation of cpp/fprime/command-response: the true branch returns
    // without any command response.
    void NO_RESPONSE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        if (this->m_busy) {
            return;
        }
        this->cmdResponse_out(opCode, cmdSeq, Fw::OK);
    }

    // Compliant: opCode and cmdSeq are saved into members; the deferred
    // response is sent from code this translation unit does not contain.
    void SAVED_ELSEWHERE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        this->m_lostOpCode = opCode;
        this->m_lostCmdSeq = cmdSeq;
    }

    // Compliant: every path calls cmdResponse_out inline.
    void INLINE_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        if (this->m_busy) {
            this->cmdResponse_out(opCode, cmdSeq, Fw::EXECUTION_ERROR);
            return;
        }
        this->cmdResponse_out(opCode, cmdSeq, Fw::OK);
    }

    // Compliant: deferred command response pattern. opCode and cmdSeq are
    // stored in member variables that a later cmdResponse_out call reads.
    void DEFERRED_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        if (this->m_busy) {
            this->cmdResponse_out(opCode, cmdSeq, Fw::EXECUTION_ERROR);
            return;
        }
        this->m_opCode = opCode;
        this->m_cmdSeq = cmdSeq;
        this->m_busy = true;
    }

    // Compliant: responds on every path via a helper that forwards opCode
    // and cmdSeq to cmdResponse_out.
    void HELPER_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { this->sendCommandResponse(opCode, cmdSeq, 0); }

    // Compliant: deferred pattern where the completing cmdResponse_out call
    // reads the saved members through a helper.
    void DEFERRED_HELPER_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        this->m_opCode = opCode;
        this->m_cmdSeq = cmdSeq;
        this->m_busy = true;
    }

    void completeDeferredViaHelper() {
        this->m_busy = false;
        this->sendCommandResponse(this->m_opCode, this->m_cmdSeq, 0);
    }

    void sendCommandResponse(FwOpcodeType opCode, U32 cmdSeq, int status) {
        this->cmdResponse_out(opCode, cmdSeq, status == 0 ? Fw::OK : Fw::EXECUTION_ERROR);
    }

    void completeDeferred() {
        this->m_busy = false;
        this->cmdResponse_out(this->m_opCode, this->m_cmdSeq, Fw::OK);
    }

    // Violation: only opCode is saved, so no later response can be sent.
    void SAVED_HALF_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { this->m_lostOpCode = opCode; }

    // Compliant: opCode and cmdSeq are handed together to a request record
    // that is sent on for a later response.
    void HANDED_OFF_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { this->sendSignal(Request(opCode, cmdSeq)); }

    // Violation: the pair goes to a function whose effect is unknown; only a
    // request record, a member store or a response counts.
    void QUEUED_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        if (this->m_busy) {
            this->enqueue(opCode, cmdSeq);
        } else {
            this->cmdResponse_out(opCode, cmdSeq, Fw::OK);
        }
    }

    // Violation: the pair is handed off on one branch only.
    void HANDED_OFF_SOMETIMES_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        if (this->m_busy) {
            this->sendSignal(Request(opCode, cmdSeq));
        }
    }

    // Violation: the rejected command is only reported in an event.
    void EVENT_ONLY_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        if (this->m_busy) {
            this->log_WARNING_HI_Rejected(Request(opCode, cmdSeq));
            return;
        }
        this->cmdResponse_out(opCode, cmdSeq, Fw::OK);
    }

    // Violation: the request record is built and dropped.
    void DROPPED_RECORD_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { Request request(opCode, cmdSeq); }

    // Violation: both values go to the same member, so one is lost.
    void SAME_MEMBER_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        this->m_cmdSeq = opCode;
        this->m_cmdSeq = cmdSeq;
    }

    // Compliant: the request record is a local that is sent on.
    void LOCAL_RECORD_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        Request request(opCode, cmdSeq);
        this->sendSignal(request);
    }

    // Compliant: the request record is stored in a member.
    void STORED_RECORD_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) { this->m_request = Request(opCode, cmdSeq); }

    // Compliant: a state machine signal carries the request record, here
    // nested in the signal's data.
    void SM_NESTED_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        this->controller_sendSignal_run(RunRequest(Request(opCode, cmdSeq), true));
    }

    // Compliant: the request record is filled in by setters and then sent to
    // a state machine.
    void SM_SETTERS_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        Request request;
        request.set_opCode(opCode);
        request.set_cmdSeq(cmdSeq);
        this->controller_sendSignal_cancel(request);
    }

    // Compliant: the request record is filled in by one setter and then sent
    // to a state machine.
    void SM_SET_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        Request request;
        request.set(opCode, cmdSeq);
        this->controller_sendSignal_cancel(request);
    }

    // Compliant: the request record is assigned to a local and then sent to a
    // state machine.
    void SM_ASSIGNED_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        Request request;
        request = Request(opCode, cmdSeq);
        this->controller_sendSignal_cancel(request);
    }

    // Compliant: the fields of a local request record are assigned and the
    // record is then sent to a state machine.
    void SM_FIELDS_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        Request request;
        request.m_opCode = opCode;
        request.m_cmdSeq = cmdSeq;
        this->controller_sendSignal_cancel(request);
    }

    // Violation: the record sent to the state machine holds the opcode only.
    void SM_HALF_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        Request request;
        request.set_opCode(opCode);
        this->controller_sendSignal_cancel(request);
    }

    // Violation: the record is filled in but a signal without data is sent.
    void SM_NOT_SENT_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        Request request;
        request.set_opCode(opCode);
        request.set_cmdSeq(cmdSeq);
        this->controller_sendSignal_stop();
    }

    // Violation: the filled-in record is sent to the state machine on one
    // branch only.
    void SM_SOMETIMES_cmdHandler(FwOpcodeType opCode, U32 cmdSeq) {
        Request request;
        request.set(opCode, cmdSeq);
        if (this->m_busy) {
            this->controller_sendSignal_cancel(request);
        }
    }

  private:
    struct Request {
        Request();
        Request(FwOpcodeType opCode, U32 cmdSeq);
        void set(FwOpcodeType opCode, U32 cmdSeq);
        void set_opCode(FwOpcodeType opCode);
        void set_cmdSeq(U32 cmdSeq);
        FwOpcodeType m_opCode;
        U32 m_cmdSeq;
    };
    struct RunRequest {
        RunRequest(const Request& request, bool block);
    };
    void controller_sendSignal_run(const RunRequest& request);
    void controller_sendSignal_cancel(const Request& request);
    void controller_sendSignal_stop();
    void sendSignal(const Request& request);
    void log_WARNING_HI_Rejected(const Request& request);
    Request m_request;
    void enqueue(FwOpcodeType opCode, U32 cmdSeq);
    void cmdResponse_out(FwOpcodeType opCode, U32 cmdSeq, Fw::CmdResponse response);

    bool m_busy = false;
    FwOpcodeType m_opCode = 0;
    U32 m_cmdSeq = 0;
    FwOpcodeType m_lostOpCode = 0;
    U32 m_lostCmdSeq = 0;
};
