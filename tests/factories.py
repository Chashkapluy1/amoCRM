import factory
import uuid
from apps.hosts.models import Host, HostBlock
from apps.jobs.models import Job, Execution, Approval, ExecutionStatus, JobStatus


class HostFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Host

    hostname = factory.Sequence(lambda n: f"host-{n:04d}.example.com")
    metadata = factory.LazyFunction(dict)
    is_active = True


class HostBlockFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = HostBlock

    host = factory.SubFactory(HostFactory)
    command_type = "RESTART_SERVICE"
    reason = "Test block"
    created_by = "test"


class JobFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Job

    external_id = factory.LazyFunction(lambda: str(uuid.uuid4()))
    command_type = "PING"
    payload = factory.LazyFunction(dict)
    host_selector = factory.LazyFunction(lambda: {"host_ids": []})
    status = JobStatus.PENDING
    priority = "normal"


class ExecutionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Execution

    job = factory.SubFactory(JobFactory)
    host = factory.SubFactory(HostFactory)
    status = ExecutionStatus.QUEUED
    max_retries = 3


class ApprovalFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Approval

    job = factory.SubFactory(JobFactory, command_type="RESTART_SERVICE",
                              status=JobStatus.WAIT_APPROVAL)
